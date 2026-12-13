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

API = "https://api.clickup.com/api/v2"
TOKEN = "pk_81234567_SECRETCLICKUPTOKEN"
WORKSPACE_ID = "9012345678"
SPACE_ID = "90120001"
FOLDER_ID = "90120002"
LIST_ID = "901200003"
TASK_ID = "86c1abcde"
FIELD_ID = "0a52c486-5f05-403b-b4fd-c512ff05131c"
LEADS = {"id": LIST_ID, "name": "Leads", "folder": {"id": FOLDER_ID}, "space": {"id": SPACE_ID}}
TASK = {"id": TASK_ID, "name": "Call Ana Lima", "status": {"status": "to do", "type": "open"}}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: leads
workflows:
  - name: list_leads
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s https://api.clickup.com/api/v2/list/901200003/task \\
            -H "Authorization: $CLICKUP_API_KEY"
        secrets: [clickup.api_key]
"""


def listed(*tasks, last_page=True) -> httpx.Response:
    """One page of the tasks of a list of ClickUp."""
    return httpx.Response(200, json={"tasks": list(tasks), "last_page": last_page})


@pytest.fixture
def clickup(declared_services):
    # No app of the suite uses ClickUp, so only the tests that need it declare it.
    module = import_module("druks.services.clickup")
    service_registry.register(module.Clickup)
    return module


@pytest.fixture
def clickup_api(monkeypatch):
    """ClickUp: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(clickup, monkeypatch):
    card = SimpleNamespace(secrets={"api_key": TOKEN})
    monkeypatch.setattr(clickup.Clickup, "get", AsyncMock(return_value=card))
    return await clickup.Clickup.get_client()


async def test_the_card_names_the_person_of_the_token(clickup, clickup_api):
    person = {
        "id": 81234567,
        "username": "Ana Lima",
        "email": "ana@example.com",
        "color": "#7b68ee",
        "profilePicture": None,
        "initials": "AL",
        "week_start_day": 1,
        "global_font_support": False,
        "timezone": "Europe/Lisbon",
    }
    clickup_api.answers = [httpx.Response(200, json={"user": person})]

    assert await clickup.Clickup.verify(clickup.Clickup.settings_model(api_key=TOKEN)) == {
        "username": "Ana Lima",
        "email": "ana@example.com",
    }

    [request] = clickup_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/user")
    assert request.headers["Authorization"] == TOKEN


async def test_the_card_refuses_a_token_that_clickup_does_not_accept(clickup, clickup_api):
    refused = {"err": "Token not found", "ECODE": "OAUTH_019"}
    clickup_api.answers = [httpx.Response(401, json=refused)]

    with pytest.raises(ServiceConnectError) as raised:
        await clickup.Clickup.verify(clickup.Clickup.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"ClickUp answered GET {API}/user with HTTP 401: OAUTH_019: Token not found"
    )


async def test_the_card_refuses_a_token_when_clickup_gives_no_answer(clickup, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await clickup.Clickup.verify(clickup.Clickup.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach ClickUp. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_clickup_its_json_with_the_token(client, clickup_api):
    workspace = {"id": WORKSPACE_ID, "name": "Acme", "members": []}
    space = {"id": SPACE_ID, "name": "Sales"}
    folder = {"id": FOLDER_ID, "name": "Pipeline", "lists": []}
    inbox = {"id": "901200004", "name": "Inbox", "folder": {"hidden": True}}
    statuses = [
        {"status": "to do", "orderindex": 0, "color": "#d3d3d3", "type": "open"},
        {"status": "complete", "orderindex": 1, "color": "#6bc950", "type": "closed"},
    ]
    field = {"id": FIELD_ID, "name": "Email", "type": "email", "type_config": {}}
    create = {
        "name": "Call Ana Lima",
        "status": "to do",
        "custom_fields": [{"id": FIELD_ID, "value": "ana@example.com"}],
    }
    update = {"status": "complete"}
    completed = {**TASK, "status": {"status": "complete", "type": "closed"}}
    value = {"value": "ana.lima@example.com"}
    comment = {"comment_text": "Called. Ana wants a demo.", "notify_all": False}
    commented = {"id": "458", "hist_id": "26508", "date": 1568036964079}
    clickup_api.answers = [
        httpx.Response(200, json={"teams": [workspace]}),
        httpx.Response(200, json={"spaces": [space]}),
        httpx.Response(200, json={"folders": [folder]}),
        httpx.Response(200, json={"lists": [LEADS]}),
        httpx.Response(200, json={"lists": [inbox]}),
        httpx.Response(200, json={**LEADS, "statuses": statuses}),
        httpx.Response(200, json={"fields": [field]}),
        httpx.Response(200, json=TASK),
        httpx.Response(200, json=TASK),
        httpx.Response(200, json=completed),
        httpx.Response(200, json={}),
        httpx.Response(200, json=commented),
    ]

    assert await client.list_workspaces() == [workspace]
    assert await client.list_spaces(WORKSPACE_ID) == [space]
    assert await client.list_folders(SPACE_ID) == [folder]
    assert await client.list_lists(FOLDER_ID) == [LEADS]
    assert await client.list_folderless_lists(SPACE_ID) == [inbox]
    assert await client.get_list(LIST_ID) == {**LEADS, "statuses": statuses}
    assert await client.list_custom_fields(LIST_ID) == [field]
    # An ID from outside, such as a form, stays in its own segment of the path.
    assert await client.get_task(f"{TASK_ID}/../86c1fghij") == TASK
    assert await client.create_task(LIST_ID, create) == TASK
    assert await client.update_task(TASK_ID, update) == completed
    assert await client.set_custom_field_value(TASK_ID, FIELD_ID, value) == {}
    assert await client.create_task_comment(TASK_ID, comment) == commented

    assert [(request.method, str(request.url)) for request in clickup_api.requests] == [
        ("GET", f"{API}/team"),
        ("GET", f"{API}/team/{WORKSPACE_ID}/space"),
        ("GET", f"{API}/space/{SPACE_ID}/folder"),
        ("GET", f"{API}/folder/{FOLDER_ID}/list"),
        ("GET", f"{API}/space/{SPACE_ID}/list"),
        ("GET", f"{API}/list/{LIST_ID}"),
        ("GET", f"{API}/list/{LIST_ID}/field"),
        ("GET", f"{API}/task/{TASK_ID}%2F..%2F86c1fghij"),
        ("POST", f"{API}/list/{LIST_ID}/task"),
        ("PUT", f"{API}/task/{TASK_ID}"),
        ("POST", f"{API}/task/{TASK_ID}/field/{FIELD_ID}"),
        ("POST", f"{API}/task/{TASK_ID}/comment"),
    ]
    # ClickUp takes a personal token as it is, with no scheme such as Bearer.
    assert {request.headers["Authorization"] for request in clickup_api.requests} == {TOKEN}
    written = [json.loads(request.content) for request in clickup_api.requests[8:]]
    assert written == [create, update, value, comment]


async def test_list_tasks_reads_each_page_until_clickup_names_the_last_page(client, clickup_api):
    second = {**TASK, "id": "86c1fghij", "name": "Call Bo Silva"}
    params = {"statuses[]": ["to do", "in progress"], "include_closed": True}
    clickup_api.answers = [listed(TASK, last_page=False), listed(second)]

    assert await client.list_tasks(LIST_ID, params) == [TASK, second]

    assert [request.url for request in clickup_api.requests] == [
        httpx.URL(f"{API}/list/{LIST_ID}/task", params={**params, "page": 0}),
        httpx.URL(f"{API}/list/{LIST_ID}/task", params={**params, "page": 1}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(401, json={"err": "Team not authorized", "ECODE": "OAUTH_027"}),
            "HTTP 401: OAUTH_027: Team not authorized",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["workspace not authorized", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_clickup(
    clickup, client, clickup_api, answer, reason
):
    clickup_api.answers = [answer]

    with pytest.raises(clickup.ClickupError) as raised:
        await client.list_tasks(LIST_ID)

    assert str(raised.value) == f"ClickUp answered GET {API}/list/{LIST_ID}/task with {reason}"


def test_a_step_of_an_app_file_takes_the_token_of_clickup(clickup, tmp_path):
    app_file = tmp_path / "leads.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
