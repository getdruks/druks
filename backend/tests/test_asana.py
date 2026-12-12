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

API = "https://app.asana.com/api/1.0"
TOKEN = "secret-asana-token"
TASKS = f"{API}/projects/1202/tasks"
WORKSPACE = {"gid": "1201", "resource_type": "workspace", "name": "Acme"}
PROJECT = {"gid": "1202", "resource_type": "project", "name": "Launch"}
TASK = {
    "gid": "1203",
    "resource_type": "task",
    "resource_subtype": "default_task",
    "name": "Write the release notes",
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: launch
workflows:
  - name: list_tasks
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://app.asana.com/api/1.0/projects/1202/tasks?limit=100" \\
            -H "Authorization: Bearer $ASANA_API_KEY"
        secrets: [asana.api_key]
"""


def listed(*objects, offset: str = "") -> httpx.Response:
    """One page of a list of Asana. ``next_page`` is null on the last page."""
    next_page = None
    if offset:
        # The uri names another host, so a client that follows it would send the token there.
        next_page = {
            "offset": offset,
            "path": f"/projects/1202/tasks?limit=100&offset={offset}",
            "uri": f"https://elsewhere.example/api/1.0/projects/1202/tasks?offset={offset}",
        }
    return httpx.Response(200, json={"data": list(objects), "next_page": next_page})


@pytest.fixture
def asana(declared_services):
    # No app of the suite uses Asana, so only the tests that need it declare it.
    module = import_module("druks.services.asana")
    service_registry.register(module.Asana)
    return module


@pytest.fixture
def asana_api(monkeypatch):
    """Asana: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(asana, monkeypatch):
    card = SimpleNamespace(identity={"email": "bot@acme.example"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(asana.Asana, "get", AsyncMock(return_value=card))
    return await asana.Asana.get_client()


async def test_the_card_names_the_user_of_the_token_and_the_workspaces_of_the_user(
    asana, asana_api
):
    user = {
        "gid": "1200",
        "resource_type": "user",
        "email": "bot@acme.example",
        "workspaces": [WORKSPACE, {"gid": "1209", "resource_type": "workspace", "name": "Labs"}],
    }
    asana_api.answers = [httpx.Response(200, json={"data": user})]

    assert await asana.Asana.verify(asana.Asana.settings_model(api_key=TOKEN)) == {
        "email": "bot@acme.example",
        "workspaces": "Acme, Labs",
    }

    [request] = asana_api.requests
    assert (request.method, request.url) == (
        "GET",
        httpx.URL(f"{API}/users/me", params={"opt_fields": "email,workspaces.name"}),
    )
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_card_refuses_a_token_that_asana_does_not_accept(asana, asana_api):
    asana_api.answers = [httpx.Response(401, json={"errors": [{"message": "Not Authorized"}]})]

    with pytest.raises(ServiceConnectError) as raised:
        await asana.Asana.verify(asana.Asana.settings_model(api_key=TOKEN))

    assert str(raised.value) == f"Asana answered GET {API}/users/me with HTTP 401: Not Authorized"


async def test_the_card_refuses_a_token_when_asana_gives_no_answer(asana, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await asana.Asana.verify(asana.Asana.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Asana. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_asana_its_json_with_the_token(client, asana_api):
    fields = {"opt_fields": "name,assignee.name,custom_fields"}
    create = {
        "data": {
            "name": "Write the release notes",
            "projects": ["1202"],
            "assignee": "1205",
            "custom_fields": {"1206": "1207"},
        },
    }
    update = {"data": {"completed": True}}
    comment = {"data": {"text": "The notes are in the doc."}}
    done = {**TASK, "completed": True}
    story = {
        "gid": "1208",
        "resource_type": "story",
        "type": "comment",
        "text": "The notes are in the doc.",
    }
    asana_api.answers = [
        listed(WORKSPACE),
        listed(PROJECT),
        listed(TASK),
        httpx.Response(201, json={"data": TASK}),
        httpx.Response(200, json={"data": done}),
        httpx.Response(201, json={"data": story}),
    ]

    assert await client.list_workspaces() == [WORKSPACE]
    assert await client.list_projects("1201", {"archived": False}) == [PROJECT]
    assert await client.list_tasks("1202", fields) == [TASK]
    assert await client.create_task(create) == {"data": TASK}
    assert await client.update_task("1203", update) == {"data": done}
    assert await client.create_comment("1203", comment) == {"data": story}

    assert [(request.method, request.url) for request in asana_api.requests] == [
        ("GET", httpx.URL(f"{API}/workspaces", params={"limit": 100})),
        (
            "GET",
            httpx.URL(f"{API}/workspaces/1201/projects", params={"archived": False, "limit": 100}),
        ),
        ("GET", httpx.URL(TASKS, params={**fields, "limit": 100})),
        ("POST", httpx.URL(f"{API}/tasks")),
        ("PUT", httpx.URL(f"{API}/tasks/1203")),
        ("POST", httpx.URL(f"{API}/tasks/1203/stories")),
    ]
    assert {request.headers["Authorization"] for request in asana_api.requests} == {
        f"Bearer {TOKEN}"
    }
    written = asana_api.requests[3:]
    assert [json.loads(request.content) for request in written] == [create, update, comment]


async def test_a_list_follows_the_offset_of_next_page_until_asana_gives_none(client, asana_api):
    older = {**TASK, "gid": "1204", "name": "Publish the post"}
    asana_api.answers = [listed(TASK, offset="eyJ0eXAiOiJKV1QifQ"), listed(older)]

    assert await client.list_tasks("1202", {"completed_since": "now"}) == [TASK, older]

    assert [request.url for request in asana_api.requests] == [
        httpx.URL(TASKS, params={"completed_since": "now", "limit": 100}),
        httpx.URL(
            TASKS, params={"completed_since": "now", "limit": 100, "offset": "eyJ0eXAiOiJKV1QifQ"}
        ),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(400, json={"errors": [{"message": "workspace: Missing input"}]}),
            "HTTP 400: workspace: Missing input",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["missing workspace", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_asana(asana, client, asana_api, answer, reason):
    asana_api.answers = [answer]

    with pytest.raises(asana.AsanaError) as raised:
        await client.create_task({"data": {"name": "Write the release notes"}})

    assert str(raised.value) == f"Asana answered POST {API}/tasks with {reason}"


def test_a_step_of_an_app_file_takes_the_token_of_asana(asana, tmp_path):
    app_file = tmp_path / "launch.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
