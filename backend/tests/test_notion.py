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

API = "https://api.notion.com"
TOKEN = "secret-notion-token"
PAGE = {
    "object": "page",
    "id": "page-1",
    "properties": {"Name": {"id": "title", "type": "title", "title": []}},
}
DATA_SOURCE = {"object": "data_source", "id": "source-1", "title": []}
HEADING = {"object": "block", "id": "block-1", "type": "heading_2", "heading_2": {}}
PARAGRAPH = {"object": "block", "id": "block-2", "type": "paragraph", "paragraph": {}}
CREATE = {
    "parent": {"data_source_id": "source-1"},
    "properties": {
        "Name": {"title": [{"text": {"content": "Ana Lima"}}]},
        "Email": {"email": "ana@example.com"},
    },
}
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
          curl -s -X POST https://api.notion.com/v1/data_sources/source-1/query \\
            -H "Authorization: Bearer $NOTION_API_KEY" \\
            -H "Notion-Version: 2026-12-01" \\
            -H "Content-Type: application/json" \\
            -d '{"page_size": 100}'
        secrets: [notion.api_key]
"""


def listed(*results, next_cursor=None) -> httpx.Response:
    """One page of a list of Notion."""
    return httpx.Response(
        200,
        json={
            "object": "list",
            "results": list(results),
            "next_cursor": next_cursor,
            "has_more": bool(next_cursor),
        },
    )


def refused(status: int, code: str, message: str) -> httpx.Response:
    """Notion's error JSON."""
    body = {
        "object": "error",
        "status": status,
        "code": code,
        "message": message,
        "request_id": "request-1",
    }
    return httpx.Response(status, json=body)


@pytest.fixture
def notion(declared_services):
    # No app of the suite uses Notion, so only the tests that need it declare it.
    module = import_module("druks.services.notion")
    service_registry.register(module.Notion)
    return module


@pytest.fixture
def notion_api(monkeypatch):
    """Notion: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(notion, monkeypatch):
    card = SimpleNamespace(identity={"workspace_name": "Acme"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(notion.Notion, "get", AsyncMock(return_value=card))
    return await notion.Notion.get_client()


@pytest.mark.parametrize(
    ("workspace_name", "fact"), [("Acme", "Acme"), (None, "")], ids=["named", "no name"]
)
async def test_the_card_names_the_workspace_of_the_connection(
    notion, notion_api, workspace_name, fact
):
    bot = {
        "object": "user",
        "id": "bot-1",
        "type": "bot",
        "bot": {
            "owner": {"type": "workspace", "workspace": True},
            "workspace_name": workspace_name,
        },
    }
    notion_api.answers = [httpx.Response(200, json=bot)]

    assert await notion.Notion.verify(notion.Notion.settings_model(api_key=TOKEN)) == {
        "workspace_name": fact
    }

    [request] = notion_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/v1/users/me")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(401, "unauthorized", "API token is invalid."),
            "HTTP 401: unauthorized: API token is invalid. Paste the current API token of the "
            "connection on the Notion card.",
        ),
        (
            refused(503, "service_unavailable", "Notion is unavailable."),
            "HTTP 503: service_unavailable: Notion is unavailable.",
        ),
    ],
    ids=["unauthorized", "unavailable"],
)
async def test_the_card_refuses_a_token_that_notion_does_not_accept(
    notion, notion_api, answer, reason
):
    notion_api.answers = [answer]

    with pytest.raises(ServiceConnectError) as raised:
        await notion.Notion.verify(notion.Notion.settings_model(api_key=TOKEN))

    assert str(raised.value) == f"Notion answered GET {API}/v1/users/me with {reason}"


async def test_the_card_refuses_a_token_when_notion_gives_no_answer(notion, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await notion.Notion.verify(notion.Notion.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Notion. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_notion_its_json_with_the_api_token_and_the_notion_version(
    client, notion_api
):
    search = {"query": "Leads", "filter": {"property": "object", "value": "data_source"}}
    query = {"filter": {"property": "Email", "email": {"equals": "ana@example.com"}}}
    update = {"properties": {"Email": {"email": "ana.lima@example.com"}}}
    append = {"children": [{"type": "paragraph", "paragraph": {"rich_text": []}}]}
    updated = {**PAGE, "last_edited_time": "2026-12-11T10:00:00.000Z"}
    notion_api.answers = [
        listed(PAGE, DATA_SOURCE),
        httpx.Response(200, json=PAGE),
        listed(HEADING, PARAGRAPH),
        listed(PAGE),
        httpx.Response(200, json=PAGE),
        httpx.Response(200, json=updated),
        listed(PARAGRAPH),
    ]

    assert await client.search(search, filter_properties=["title", "Status"]) == [
        PAGE,
        DATA_SOURCE,
    ]
    assert await client.get_page("page-1") == PAGE
    assert await client.list_block_children("page-1") == [HEADING, PARAGRAPH]
    assert await client.query_data_source(
        "source-1", query, filter_properties=["Name", "Email"]
    ) == [PAGE]
    assert await client.create_page(CREATE) == PAGE
    assert await client.update_page("page-1", update) == updated
    assert await client.append_block_children("page-1", append) == {
        "object": "list",
        "results": [PARAGRAPH],
        "next_cursor": None,
        "has_more": False,
    }

    assert [(request.method, str(request.url)) for request in notion_api.requests] == [
        ("POST", f"{API}/v1/search?filter_properties=title&filter_properties=Status"),
        ("GET", f"{API}/v1/pages/page-1"),
        ("GET", f"{API}/v1/blocks/page-1/children?page_size=100"),
        (
            "POST",
            f"{API}/v1/data_sources/source-1/query?filter_properties=Name&filter_properties=Email",
        ),
        ("POST", f"{API}/v1/pages"),
        ("PATCH", f"{API}/v1/pages/page-1"),
        ("PATCH", f"{API}/v1/blocks/page-1/children"),
    ]
    assert {
        (request.headers["Authorization"], request.headers["Notion-Version"])
        for request in notion_api.requests
    } == {(f"Bearer {TOKEN}", "2026-12-01")}
    searched, read, children, queried, *written = notion_api.requests
    assert not read.content and not children.content
    assert [json.loads(request.content) for request in (searched, queried, *written)] == [
        {**search, "page_size": 100},
        {**query, "page_size": 100},
        CREATE,
        update,
        append,
    ]


async def test_a_list_call_follows_next_cursor_until_has_more_is_false(client, notion_api):
    notion_api.answers = [
        listed(HEADING, next_cursor="cursor-2"),
        listed(PARAGRAPH),
        listed(PAGE, next_cursor="cursor-3"),
        listed(DATA_SOURCE),
    ]

    assert await client.list_block_children("page-1") == [HEADING, PARAGRAPH]
    assert await client.query_data_source("source-1") == [PAGE, DATA_SOURCE]

    _, children, _, query = notion_api.requests
    assert str(children.url) == (
        f"{API}/v1/blocks/page-1/children?page_size=100&start_cursor=cursor-2"
    )
    assert json.loads(query.content) == {"page_size": 100, "start_cursor": "cursor-3"}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(
                404,
                "object_not_found",
                "Could not find page with ID: page-1. Make sure the relevant pages and "
                "databases are shared with your integration.",
            ),
            "HTTP 404: object_not_found: Could not find page with ID: page-1. Make sure the "
            "relevant pages and databases are shared with your integration.",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["unshared page", "page with no json"],
)
async def test_a_refused_call_raises_the_message_of_notion(
    notion, client, notion_api, answer, reason
):
    notion_api.answers = [answer]

    with pytest.raises(notion.NotionError) as raised:
        await client.get_page("page-1")

    assert str(raised.value) == f"Notion answered GET {API}/v1/pages/page-1 with {reason}"


def test_a_step_of_an_app_file_takes_the_api_token_of_notion(notion, tmp_path):
    app_file = tmp_path / "leads.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
