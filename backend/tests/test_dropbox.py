import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl, urlparse

import httpx
import pytest
from conftest import connect_service
from druks.db import db_session
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection
from druks.testing import asgi_client, configure_app_for_test, make_settings

API = "https://api.dropboxapi.com/2"
CONTENT = "https://content.dropboxapi.com/2"
TOKEN = "https://api.dropboxapi.com/oauth2/token"
TOKENS = {
    "access_token": "at-dropbox",
    "expires_in": 14400,
    "token_type": "bearer",
    "scope": "account_info.read",
    "refresh_token": "refresh-token-1",
    "account_id": "dbid:ana",
}
REPORT = {".tag": "file", "name": "report.csv", "path_display": "/Test/report.csv", "rev": "a1"}
SUMMARY = {**REPORT, "name": "summary.txt", "path_display": "/Test/summary.txt", "rev": "b2"}


@pytest.fixture
def dropbox(declared_services):
    # No app of the suite uses Dropbox, so only the tests that need it declare it.
    module = import_module("druks.services.dropbox")
    service_registry.register(module.Dropbox)
    return module


@pytest.fixture
def dropbox_api(monkeypatch):
    """Dropbox: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def card(dropbox, druks_db):
    return await connect_service(
        "dropbox", identity={"client_id": "app-key"}, secrets={"client_secret": "app-secret"}
    )


@pytest.fixture
async def files(dropbox, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-dropbox"))
    connection = Connection(dropbox.Dropbox, SimpleNamespace(id="sign-in-1"))
    return await dropbox.Dropbox.get_client(connection)


async def sign_in(tmp_path) -> httpx.Response:
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = await http.get("/api/oauth/dropbox/connect")
        state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
        return await http.get("/api/oauth/callback", params={"state": state, "code": "code-1"})


async def test_a_sign_in_is_the_account_that_dropbox_reads(card, dropbox_api, tmp_path):
    account = {
        "account_id": "dbid:ana",
        "name": {"display_name": "Ana Lima"},
        "email": "ana@example.com",
    }
    dropbox_api.answers = [httpx.Response(200, json=TOKENS), httpx.Response(200, json=account)]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [(request.method, str(request.url)) for request in dropbox_api.requests] == [
        ("POST", TOKEN),
        ("POST", f"{API}/users/get_current_account"),
    ]
    assert not dropbox_api.requests[1].content
    [row] = await VaultSecret.list_connections(db_session(), Audience.service("dropbox"))
    assert row.identity == {
        "account_id": "dbid:ana",
        "email": "ana@example.com",
        "name": "Ana Lima",
    }


async def test_dropbox_refusing_the_read_of_the_account_stores_no_sign_in(
    card, dropbox_api, tmp_path
):
    missing_scope = {
        "error_summary": "missing_scope/..",
        "error": {".tag": "missing_scope", "required_scope": "account_info.read"},
    }
    dropbox_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(401, json=missing_scope),
    ]

    page = await sign_in(tmp_path)

    assert page.status_code == 400
    assert "the token lacks the scope account_info.read" in page.text
    assert not await VaultSecret.list_connections(db_session(), Audience.service("dropbox"))


async def test_each_call_sends_dropbox_its_arguments_with_the_token_of_the_sign_in(
    files, dropbox_api
):
    content = b"a,b\n1,2\n"
    dropbox_api.answers = [
        httpx.Response(200, json={"entries": [REPORT], "cursor": "cursor-1", "has_more": True}),
        httpx.Response(200, json={"entries": [SUMMARY], "cursor": "cursor-2", "has_more": False}),
        httpx.Response(200, json=SUMMARY),
        httpx.Response(200, content=content, headers={"Dropbox-API-Result": json.dumps(REPORT)}),
        httpx.Response(200, json=SUMMARY),
    ]

    assert await files.list_folder("/Test") == [REPORT, SUMMARY]
    assert await files.get_metadata("/Test/summary.txt") == SUMMARY
    assert await files.download("/Test/Relatório\x7f.csv") == (REPORT, content)
    assert await files.upload("/Test/summary.txt", b"2 lines") == SUMMARY

    assert [str(request.url) for request in dropbox_api.requests] == [
        f"{API}/files/list_folder",
        f"{API}/files/list_folder/continue",
        f"{API}/files/get_metadata",
        f"{CONTENT}/files/download",
        f"{CONTENT}/files/upload",
    ]
    assert {request.headers["Authorization"] for request in dropbox_api.requests} == {
        "Bearer at-dropbox"
    }
    listed, continued, read, downloaded, uploaded = dropbox_api.requests
    assert [json.loads(request.content) for request in (listed, continued, read)] == [
        {"path": "/Test"},
        {"cursor": "cursor-1"},
        {"path": "/Test/summary.txt"},
    ]
    assert downloaded.headers["Dropbox-API-Arg"] == '{"path": "/Test/Relat\\u00f3rio\\u007f.csv"}'
    assert json.loads(uploaded.headers["Dropbox-API-Arg"]) == {
        "path": "/Test/summary.txt",
        "mode": "add",
        "autorename": False,
    }
    assert uploaded.content == b"2 lines"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                409,
                json={
                    "error_summary": "path/not_found/..",
                    "error": {".tag": "path", "path": {".tag": "not_found"}},
                },
            ),
            "HTTP 409: path/not_found/..",
        ),
        (
            httpx.Response(400, text='Error in call to API function "files/get_metadata"'),
            'HTTP 400: Error in call to API function "files/get_metadata"',
        ),
    ],
    ids=["dropbox error", "plain text"],
)
async def test_a_refused_call_raises_the_message_of_dropbox(
    dropbox, files, dropbox_api, answer, reason
):
    dropbox_api.answers = [answer]

    with pytest.raises(dropbox.DropboxError) as raised:
        await files.get_metadata("/Test/report.csv")

    assert str(raised.value) == f"Dropbox answered POST {API}/files/get_metadata with {reason}"


async def test_the_token_goes_only_to_dropbox(dropbox, dropbox_api):
    client = dropbox.client.DropboxClient("at-dropbox")

    with pytest.raises(dropbox.exceptions.DropboxError, match="does not lead to"):
        await client.request("https://api.dropboxapi.com.example.com/2/files/list_folder")

    assert not dropbox_api.requests
