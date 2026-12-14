import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import Service, ServiceConnectError
from druks.settings import configure_settings
from druks.testing import make_settings
from druks.workflows import _get_secret_refs
from pydantic import ValidationError

CLOUD_ID = "1324a887-45db-1bf4-1e99-ef0ff456d421"
API = f"https://api.atlassian.com/ex/confluence/{CLOUD_ID}/wiki/api/v2"
EMAIL = "ana@acme.test"
KEY = "secret-atlassian-token"
# Basic, and the base64 of EMAIL:KEY.
BASIC = "Basic YW5hQGFjbWUudGVzdDpzZWNyZXQtYXRsYXNzaWFuLXRva2Vu"
SPACE_ID = "65538"
PAGE_ID = "98305"
STORAGE = "<p>Druks 1.4 adds the Confluence service.</p>"
PAGE = {
    "id": PAGE_ID,
    "status": "current",
    "title": "Release notes",
    "spaceId": SPACE_ID,
    "version": {"number": 3},
    "body": {"storage": {"representation": "storage", "value": STORAGE}},
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: release_notes
workflows:
  - name: read_notes
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s -u "ana@acme.test:$CONFLUENCE_API_KEY" \\
            "https://api.atlassian.com/ex/confluence/$CONFLUENCE_CLOUD_ID/wiki/api/v2/spaces"
        secrets: [confluence.api_key]
"""


def refused(status: int, code: str, title: str) -> httpx.Response:
    """Confluence's error JSON."""
    return httpx.Response(
        status, json={"errors": [{"status": status, "code": code, "title": title, "detail": None}]}
    )


@pytest.fixture
def confluence(declared_services):
    # No app of the suite uses Confluence, so only the tests that need it declare it.
    module = import_module("druks.services.confluence")
    service_registry.register(module.Confluence)
    return module


@pytest.fixture
def confluence_api(monkeypatch):
    """Confluence: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(confluence, monkeypatch):
    card = SimpleNamespace(
        identity={"cloud_id": CLOUD_ID, "email": EMAIL}, secrets={"api_key": KEY}
    )
    monkeypatch.setattr(confluence.Confluence, "get", AsyncMock(return_value=card))
    return await confluence.Confluence.get_client()


async def test_the_card_checks_the_cloud_id_and_the_token_at_the_gateway(
    confluence, confluence_api
):
    space = {"id": SPACE_ID, "key": "ENG", "name": "Engineering", "status": "current"}
    confluence_api.answers = [httpx.Response(200, json={"results": [space]})]
    pasted = confluence.Confluence.settings_model(cloud_id=CLOUD_ID, email=EMAIL, api_key=KEY)

    assert await confluence.Confluence.verify(pasted) == {}

    [spaces] = confluence_api.requests
    assert (spaces.method, spaces.url) == ("GET", httpx.URL(f"{API}/spaces?limit=1"))
    assert spaces.headers["Authorization"] == BASIC


async def test_the_card_refuses_an_api_token_that_confluence_does_not_accept(
    confluence, confluence_api
):
    confluence_api.answers = [refused(401, "UNAUTHORIZED", "Unauthorized")]
    pasted = confluence.Confluence.settings_model(cloud_id=CLOUD_ID, email=EMAIL, api_key=KEY)

    with pytest.raises(ServiceConnectError) as raised:
        await confluence.Confluence.verify(pasted)

    assert str(raised.value) == (
        f"Confluence answered GET {API}/spaces with HTTP 401: UNAUTHORIZED: Unauthorized"
    )


@pytest.mark.parametrize("cloud_id", ["acme", "https://acme.atlassian.net", f"{CLOUD_ID}/wiki"])
def test_the_card_refuses_a_cloud_id_that_is_no_uuid(confluence, cloud_id):
    with pytest.raises(ValidationError):
        confluence.Confluence.settings_model(cloud_id=cloud_id, email=EMAIL, api_key=KEY)


async def test_a_card_pasted_on_the_services_page_gives_the_client_and_the_box_the_cloud_id(
    confluence, confluence_api, druks_db
):
    confluence_api.answers = [httpx.Response(200, json={"results": []})]

    await confluence.Confluence.connect({"cloud_id": CLOUD_ID, "email": EMAIL, "api_key": KEY})

    assert (await confluence.Confluence.get_client()).url == API
    _, env = await _get_secret_refs((confluence.Confluence.fields.api_key,))
    assert env == {"CONFLUENCE_CLOUD_ID": CLOUD_ID, "CONFLUENCE_EMAIL": EMAIL}


async def test_a_druks_toml_table_gives_the_client_and_the_box_the_cloud_id(
    confluence, confluence_api, druks_db, tmp_path
):
    table = {"cloud_id": CLOUD_ID, "email": EMAIL, "api_key": KEY}
    configure_settings(make_settings(tmp_path, services={"confluence": table}))

    await Service.sync_configuration(druks_db)

    # The sync checks nothing at Atlassian, so the card itself names the site.
    assert confluence_api.requests == []
    assert (await confluence.Confluence.get_client()).url == API
    _, env = await _get_secret_refs((confluence.Confluence.fields.api_key,))
    assert env == {"CONFLUENCE_CLOUD_ID": CLOUD_ID, "CONFLUENCE_EMAIL": EMAIL}


def test_the_authorization_of_the_card_is_basic_of_the_email_and_the_api_token(confluence):
    login = SimpleNamespace(
        identity={"cloud_id": CLOUD_ID, "email": EMAIL}, secrets={"api_key": KEY}
    )

    assert confluence.Confluence.Authentication.get_authorization(login) == BASIC


async def test_each_call_sends_confluence_the_page_with_the_api_token(client, confluence_api):
    space = {"id": SPACE_ID, "key": "ENG", "name": "Engineering", "status": "current"}
    confluence_api.answers = [
        httpx.Response(200, json={"results": [space]}),
        httpx.Response(200, json=PAGE),
        httpx.Response(200, json=PAGE),
        httpx.Response(200, json={**PAGE, "version": {"number": 4}}),
    ]

    assert await client.list_spaces({"keys": "ENG"}) == [space]
    assert await client.get_page(PAGE_ID) == PAGE
    await client.create_page(SPACE_ID, "Release notes", STORAGE, parent_id="98306")
    await client.update_page(PAGE_ID, "Release notes", STORAGE, 4)

    assert [(request.method, request.url) for request in confluence_api.requests] == [
        ("GET", httpx.URL(f"{API}/spaces?keys=ENG")),
        ("GET", httpx.URL(f"{API}/pages/{PAGE_ID}?body-format=storage")),
        ("POST", httpx.URL(f"{API}/pages")),
        ("PUT", httpx.URL(f"{API}/pages/{PAGE_ID}")),
    ]
    assert {request.headers["Authorization"] for request in confluence_api.requests} == {BASIC}
    *_, created, updated = confluence_api.requests
    body = {"representation": "storage", "value": STORAGE}
    assert json.loads(created.content) == {
        "spaceId": SPACE_ID,
        "status": "current",
        "title": "Release notes",
        "body": body,
        "parentId": "98306",
    }
    assert json.loads(updated.content) == {
        "id": PAGE_ID,
        "status": "current",
        "title": "Release notes",
        "body": body,
        "version": {"number": 4},
    }


async def test_a_list_reads_each_part_from_the_gateway_with_the_cursor_of_its_link(
    client, confluence_api
):
    notes, runbook, roadmap = {"id": "98305"}, {"id": "98306"}, {"id": "98307"}
    # Confluence names the next part with a path of the site. The second link names another
    # host, and the client still asks the gateway.
    on_the_site = {"Link": f'</wiki/api/v2/pages?space-id={SPACE_ID}&cursor=c2>; rel="next"'}
    elsewhere = {"Link": '<https://attacker.test/collect?cursor=c3>; rel="next"'}
    confluence_api.answers = [
        httpx.Response(200, json={"results": [notes]}, headers=on_the_site),
        httpx.Response(200, json={"results": [runbook]}, headers=elsewhere),
        httpx.Response(200, json={"results": [roadmap]}),
    ]

    assert await client.list_pages({"space-id": SPACE_ID}) == [notes, runbook, roadmap]

    assert [request.url for request in confluence_api.requests] == [
        httpx.URL(f"{API}/pages", params={"space-id": SPACE_ID}),
        httpx.URL(f"{API}/pages", params={"space-id": SPACE_ID, "cursor": "c2"}),
        httpx.URL(f"{API}/pages", params={"space-id": SPACE_ID, "cursor": "c3"}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (refused(404, "NOT_FOUND", "Not Found"), "HTTP 404: NOT_FOUND: Not Found"),
        (httpx.Response(502, text="<html>Bad Gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["restricted page", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_confluence(
    confluence, client, confluence_api, answer, reason
):
    confluence_api.answers = [answer]

    with pytest.raises(confluence.ConfluenceError) as raised:
        await client.get_page(PAGE_ID)

    assert str(raised.value) == f"Confluence answered GET {API}/pages/{PAGE_ID} with {reason}"


def test_a_step_of_an_app_file_takes_the_api_token_of_confluence(confluence, tmp_path):
    app_file = tmp_path / "release_notes.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
