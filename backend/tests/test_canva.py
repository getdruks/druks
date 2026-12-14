import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl, urlparse

import httpx
import pytest
from conftest import connect_service
from druks.db import db_session
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, OauthExchangeError
from druks.testing import asgi_client, configure_app_for_test, make_settings

API = "https://api.canva.com/rest/v1"
DESIGN_URL = f"{API}/designs/DAFVztcvd9z"
EXPORT_ID = "e08861ae-3b29-45db-8dc1-1fe0bf7f1cc8"
EXPORT_URL = f"{API}/exports/{EXPORT_ID}"
TOKEN = "secret-canva-access-token"
TOKENS = {
    "access_token": TOKEN,
    "refresh_token": "refresh-token-1",
    "expires_in": 14400,
    "token_type": "Bearer",
    "scope": "design:meta:read",
}
USER = {"user_id": "auDAbliZ2rQNNOsUl5OLu", "team_id": "Oi2RJILTrKk0KRhRUZozX"}
DESIGN = {
    "id": "DAFVztcvd9z",
    "title": "Q4 review",
    "owner": USER,
    "urls": {
        "edit_url": "https://www.canva.com/api/design/eyJhbGciOiJIUzI1NiJ9/edit",
        "view_url": "https://www.canva.com/api/design/eyJhbGciOiJIUzI1NiJ9/view",
    },
    "page_count": 3,
}
LICENSE = "User doesn't have the required license to export in PRO quality."
APP_FILE = """
apiVersion: druks/v1
kind: App
name: designs
records:
  - name: Designer
    fields:
      - {name: account, type: canva, key: true}
workflows:
  - name: list_designs
    record: Designer
    runs: {onDemand: true}
    steps:
      - name: list
        run: 'curl -s -H "Authorization: Bearer $CANVA" https://api.canva.com/rest/v1/designs'
        access: [canva.read]
"""


@pytest.fixture
def canva(declared_services):
    # No app of the suite uses Canva, so only the tests that need it declare it.
    module = import_module("druks.services.canva")
    service_registry.register(module.Canva)
    return module


@pytest.fixture
def canva_api(monkeypatch):
    """Canva: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def card(canva, druks_db):
    return await connect_service(
        "canva", identity={"client_id": "druks"}, secrets={"client_secret": "canva-secret"}
    )


@pytest.fixture
async def client(canva, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=TOKEN))
    connection = Connection(canva.Canva, SimpleNamespace(id="sign-in-1"))
    return await canva.Canva.get_client(connection)


async def sign_in(tmp_path) -> httpx.Response:
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = await http.get("/api/oauth/canva/connect")
        state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
        return await http.get("/api/oauth/callback", params={"state": state, "code": "code-1"})


async def test_a_sign_in_is_the_canva_user_that_users_me_names(card, canva_api, tmp_path):
    canva_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(200, json={"team_user": USER}),
        httpx.Response(200, json={"profile": {"display_name": "Ana Lima"}}),
    ]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [(request.method, str(request.url)) for request in canva_api.requests] == [
        ("POST", f"{API}/oauth/token"),
        ("GET", f"{API}/users/me"),
        ("GET", f"{API}/users/me/profile"),
    ]
    assert canva_api.requests[1].headers["Authorization"] == f"Bearer {TOKEN}"
    [row] = await VaultSecret.list_connections(db_session(), Audience.service("canva"))
    assert row.identity == {**USER, "name": "Ana Lima"}


async def test_canva_refusing_the_read_of_the_user_stores_no_sign_in(card, canva_api, tmp_path):
    refusal = {"code": "invalid_access_token", "message": "Access token is invalid"}
    canva_api.answers = [httpx.Response(200, json=TOKENS), httpx.Response(401, json=refusal)]

    page = await sign_in(tmp_path)

    assert page.status_code == 400
    assert "invalid_access_token: Access token is invalid" in page.text
    assert not await VaultSecret.list_connections(db_session(), Audience.service("canva"))


async def test_a_sign_in_fails_when_canva_gives_no_answer(canva, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(OauthExchangeError) as raised:
        await canva.Canva.Authentication.get_identity(TOKEN)

    assert str(raised.value) == (
        "OAuth exchange for 'canva' failed: Druks could not reach Canva. Connect it again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


def test_a_refresh_token_that_canva_no_longer_takes_ends_the_grant(canva):
    refusal = {"code": "invalid_grant", "message": "Invalid refresh token."}

    assert canva.Canva.Authentication.is_grant_revoked(httpx.Response(400, json=refusal))


async def test_each_call_sends_canva_its_json_with_the_access_token(client, canva_api):
    preset = {"design_type": {"type": "preset", "name": "presentation"}, "title": "Q4 review"}
    pdf = {"type": "pdf", "pages": [1, 2]}
    started = {"id": EXPORT_ID, "status": "in_progress"}
    finished = {
        "id": EXPORT_ID,
        "status": "success",
        "urls": ["https://export-download.canva.com/DAFVztcvd9z/1.pdf"],
    }
    canva_api.answers = [
        httpx.Response(200, json={"design": DESIGN}),
        httpx.Response(200, json={"design": DESIGN}),
        httpx.Response(200, json={"job": started}),
        httpx.Response(200, json={"job": finished}),
    ]

    assert await client.get_design("DAFVztcvd9z") == DESIGN
    assert await client.create_design(preset) == DESIGN
    assert await client.create_export_job("DAFVztcvd9z", pdf) == started
    assert await client.get_export_job(EXPORT_ID) == finished

    assert [(request.method, request.url) for request in canva_api.requests] == [
        ("GET", httpx.URL(DESIGN_URL)),
        ("POST", httpx.URL(f"{API}/designs")),
        ("POST", httpx.URL(f"{API}/exports")),
        ("GET", httpx.URL(EXPORT_URL)),
    ]
    assert {request.headers["Authorization"] for request in canva_api.requests} == {
        f"Bearer {TOKEN}"
    }
    _, create, export, _ = canva_api.requests
    assert [json.loads(request.content) for request in (create, export)] == [
        preset,
        {"design_id": "DAFVztcvd9z", "format": pdf},
    ]


async def test_a_list_asks_canva_for_the_page_after_each_continuation(client, canva_api):
    older = {**DESIGN, "id": "DAFVztcvd8y", "title": "Q3 review"}
    continuation = "RkFGMgXlsVTDbMd:MR3L0QjiaUzycIAjx0yMyuNiV0OildoiOwL0x32G4NjNu4F"
    canva_api.answers = [
        httpx.Response(200, json={"items": [DESIGN], "continuation": continuation}),
        httpx.Response(200, json={"items": [older]}),
    ]

    assert await client.list_designs(query="review") == [DESIGN, older]

    search = {"query": "review", "limit": 100}
    assert [request.url for request in canva_api.requests] == [
        httpx.URL(f"{API}/designs", params=search),
        httpx.URL(f"{API}/designs", params={**search, "continuation": continuation}),
    ]


async def test_an_export_that_canva_could_not_finish_raises_its_error(canva, client, canva_api):
    error = {"code": "license_required", "message": LICENSE}
    job = {"id": EXPORT_ID, "status": "failed", "error": error}
    canva_api.answers = [httpx.Response(200, json={"job": job})]

    with pytest.raises(canva.CanvaError) as raised:
        await client.get_export_job(EXPORT_ID)

    assert str(raised.value) == (
        f"Canva could not finish the export job {EXPORT_ID}: license_required: {LICENSE}"
    )


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                403,
                json={"code": "missing_scope", "message": "Missing scopes: [design:content:read]"},
            ),
            "HTTP 403: missing_scope: Missing scopes: [design:content:read]",
        ),
        (
            httpx.Response(
                404, json={"code": "not_found", "message": "export job result has expired."}
            ),
            "HTTP 404: not_found: export job result has expired.",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["missing scope", "expired export", "answer with no json"],
)
async def test_a_refused_call_raises_the_error_of_canva(canva, client, canva_api, answer, reason):
    canva_api.answers = [answer]

    with pytest.raises(canva.CanvaError) as raised:
        await client.get_export_job(EXPORT_ID)

    assert str(raised.value) == f"Canva answered GET {EXPORT_URL} with {reason}"


def test_a_step_of_an_app_file_takes_the_sign_in_of_canva(canva, tmp_path):
    app_file = tmp_path / "designs.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
