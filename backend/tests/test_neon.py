import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

PROJECT_ID = "dry-heart-13671059"
API = f"https://console.neon.tech/api/v2/projects/{PROJECT_ID}"
BRANCHES = f"{API}/branches"
KEY = "napi_secret-neon-api-key"
MAIN = {"id": "br-wispy-dew-591433", "name": "main", "default": True, "protected": False}
PREVIEW = {
    "id": "br-young-forest-a5b6c7d8",
    "parent_id": "br-wispy-dew-591433",
    "name": "preview/pr-42",
    "default": False,
    "protected": False,
}
CREATE = {
    "id": "22acbb37-209b-4b90-a39c-8460090e1329",
    "action": "create_branch",
    "status": "running",
}
PASSWORD = "secret-role-password"
URI = f"postgresql://neondb_owner:{PASSWORD}@ep-cool-darkness-123456.aws.neon.tech/neondb"
APP_FILE = """
apiVersion: druks/v1
kind: App
name: previews
workflows:
  - name: list_branches
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://console.neon.tech/api/v2/projects/$NEON_PROJECT_ID/branches" \\
            -H "Authorization: Bearer $NEON_API_KEY"
        secrets: [neon.api_key]
"""


def listed(*branches, cursor: str = "") -> httpx.Response:
    """One page of the branches of the project. Neon leaves ``next`` out on the last page."""
    pagination = {"sort_by": "updated_at", "sort_order": "desc"}
    if cursor:
        pagination["next"] = cursor
    return httpx.Response(200, json={"branches": list(branches), "pagination": pagination})


@pytest.fixture
def neon(declared_services):
    # No app of the suite uses Neon, so only the tests that need it declare it.
    module = import_module("druks.services.neon")
    service_registry.register(module.Neon)
    return module


@pytest.fixture
def neon_api(monkeypatch):
    """Neon: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(neon):
    return neon.Neon.settings_model(project_id=PROJECT_ID, api_key=KEY)


@pytest.fixture
async def client(neon, monkeypatch):
    card = SimpleNamespace(
        identity={"project_id": PROJECT_ID, "project_name": "druks-smoke"},
        secrets={"api_key": KEY},
    )
    monkeypatch.setattr(neon.Neon, "get", AsyncMock(return_value=card))
    return await neon.Neon.get_client()


async def test_the_card_names_the_project_of_the_key(neon, settings, neon_api):
    project = {"id": PROJECT_ID, "name": "druks-smoke", "region_id": "aws-us-east-2"}
    neon_api.answers = [httpx.Response(200, json={"project": project})]

    assert await neon.Neon.verify(settings) == {"project_name": "druks-smoke"}

    [request] = neon_api.requests
    assert (request.method, str(request.url)) == ("GET", API)
    assert request.headers["Authorization"] == f"Bearer {KEY}"


async def test_the_card_refuses_a_key_that_cannot_reach_the_project(neon, settings, neon_api):
    neon_api.answers = [httpx.Response(404, json={"message": "project not found"})]

    with pytest.raises(ServiceConnectError) as raised:
        await neon.Neon.verify(settings)

    assert str(raised.value) == f"Neon answered GET {API} with HTTP 404: project not found"


async def test_the_card_refuses_a_key_when_neon_gives_no_answer(
    neon, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await neon.Neon.verify(settings)

    assert str(raised.value) == "Druks could not reach Neon. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_neon_its_json_with_the_key_on_the_project_of_the_card(
    client, neon_api
):
    branch = {**PREVIEW, "current_state": "init"}
    endpoint = {"id": "ep-cool-darkness-123456", "type": "read_write"}
    database = {"name": "neondb", "owner_name": "neondb_owner"}
    created = {
        "branch": branch,
        "endpoints": [endpoint],
        "operations": [CREATE],
        "roles": [{"name": "neondb_owner", "password": PASSWORD}],
        "databases": [database],
        "connection_uris": [
            {"connection_uri": URI, "connection_parameters": {"password": PASSWORD}}
        ],
    }
    finished = {**CREATE, "status": "finished"}
    deleted = {"branch": PREVIEW, "operations": [{**CREATE, "action": "delete_timeline"}]}
    neon_api.answers = [
        listed(MAIN, PREVIEW),
        httpx.Response(201, json=created),
        httpx.Response(200, json={"operation": finished}),
        httpx.Response(200, json={"uri": URI}),
        httpx.Response(200, json=deleted),
    ]
    body = {"branch": {"name": "preview/pr-42", "parent_id": MAIN["id"]}}

    assert await client.list_branches({"search": "preview/"}) == [MAIN, PREVIEW]
    assert await client.create_branch(body) == {
        "branch": branch,
        "endpoints": [endpoint],
        "operations": [CREATE],
        "databases": [database],
    }
    assert await client.get_operation(CREATE["id"]) == finished
    uri = await client.get_connection_uri(
        PREVIEW["id"], database_name="neondb", role_name="neondb_owner"
    )
    assert uri == URI
    assert await client.delete_branch(PREVIEW["id"]) == deleted

    connection = {
        "branch_id": PREVIEW["id"],
        "database_name": "neondb",
        "role_name": "neondb_owner",
        "pooled": "false",
    }
    assert [(request.method, request.url) for request in neon_api.requests] == [
        ("GET", httpx.URL(BRANCHES, params={"search": "preview/", "limit": 10000})),
        ("POST", httpx.URL(BRANCHES)),
        ("GET", httpx.URL(f"{API}/operations/{CREATE['id']}")),
        ("GET", httpx.URL(f"{API}/connection_uri", params=connection)),
        ("DELETE", httpx.URL(f"{BRANCHES}/{PREVIEW['id']}")),
    ]
    assert {request.headers["Authorization"] for request in neon_api.requests} == {f"Bearer {KEY}"}
    assert json.loads(neon_api.requests[1].content) == {
        "endpoints": [{"type": "read_write"}],
        **body,
    }


@pytest.mark.parametrize("branch_id", ["", ".", "..", "preview/pr-42", "br-test/child"])
async def test_delete_requires_a_branch_id(neon, client, neon_api, branch_id):
    with pytest.raises(neon.NeonError, match="branch ID"):
        await client.delete_branch(branch_id)

    assert not neon_api.requests


async def test_a_list_follows_the_cursor_of_the_page_until_neon_gives_none(client, neon_api):
    cursor = "eyJpZCI6ImJyLXlvdW5nLWZvcmVzdCJ9"
    neon_api.answers = [listed(PREVIEW, cursor=cursor), listed(MAIN)]

    assert await client.list_branches() == [PREVIEW, MAIN]

    assert [request.url for request in neon_api.requests] == [
        httpx.URL(BRANCHES, params={"limit": 10000}),
        httpx.URL(BRANCHES, params={"limit": 10000, "cursor": cursor}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(400, json={"message": "cannot delete default branch"}),
            "HTTP 400: cannot delete default branch",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["default branch", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_neon(neon, client, neon_api, answer, reason):
    neon_api.answers = [answer]

    with pytest.raises(neon.NeonError) as raised:
        await client.delete_branch(MAIN["id"])

    assert str(raised.value) == f"Neon answered DELETE {BRANCHES}/{MAIN['id']} with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_neon(neon, tmp_path):
    app_file = tmp_path / "previews.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
