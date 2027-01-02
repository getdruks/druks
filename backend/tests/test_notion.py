import json
import logging
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from operator import ge, itemgetter, lt
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from conftest import bind_ambient_session, set_endpoint
from druks.accounts.models import Account
from druks.apps.loader import load_installed_apps
from druks.manifests import loader
from druks.manifests.check import check_manifests
from druks.manifests.files import ManifestSet
from druks.manifests.starts import EventDelivery
from druks.manifests.tables import change_file_tables
from druks.registry import get_app, get_workflow, service_registry
from druks.services.exceptions import (
    OauthExchangeError,
    ServiceConnectError,
    ServiceNotConnectedError,
)
from druks.services.sign_ins import list_connections
from druks.settings import configure_settings, get_settings
from druks.testing import seed_run
from druks.workflows import _bind_instance

API = "https://api.notion.com"
TOKEN = "secret-notion-token"
LEADS = "8e2b6f0a-4c1d-4a5e-9b3f-2d7c1e6a9f40"
TASKS = "3f9a1c7e-5b2d-4e8f-a6c4-0b1d9e7f2a53"
WIKI = "6b4e2d9f-8a1c-4f3e-b7d5-9c0a2e4f6b18"
PERSON = "5d1e8a3c-7f2b-4c9a-b0e6-1a4d8c3f7e92"
EDITOR = "c7a4e1b9-2d6f-4b8a-9e3c-5f0d7a2b6c14"
PAGE = {
    "object": "page",
    "id": "page-1",
    "url": "https://app.notion.com/p/page-1",
    "last_edited_time": "2026-12-18T10:00:00.000Z",
    "in_trash": False,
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


def add_data_source(
    server, database_id: str, minute: str = "10:00", wiki: dict | None = None
) -> dict:
    """Add a data source of the database ``database_id``, made at ``minute`` of 2026-12-18,
    to the Notion of ``server``. With ``wiki``, the database is in the wiki of that data
    source."""
    data_source = {
        "object": "data_source",
        "id": str(uuid4()),
        "created_time": f"2026-12-18T{minute}:00.000Z",
        "parent": {"type": "database_id", "database_id": database_id},
    }
    if wiki:
        data_source["database_parent"] = {"type": "data_source_id", "data_source_id": wiki["id"]}
    server.data_sources.append(data_source)
    return data_source


def add_page(server, data_source: dict | None, minute: str, title: tuple[str, ...] = ()) -> str:
    """Add a page that someone created at ``minute`` of 2026-12-18 to ``data_source``, or
    to no database, and return its ID. ``title`` gives the parts of the rich text of its
    title."""
    page_id = str(uuid4())
    parent = {"type": "workspace", "workspace": True}
    if data_source:
        parent = {
            "type": "data_source_id",
            "data_source_id": data_source["id"],
            "database_id": data_source["parent"]["database_id"],
        }
    server.pages.append(
        {
            "object": "page",
            "id": page_id,
            "created_time": f"2026-12-18T{minute}:00.000Z",
            "created_by": {"object": "user", "id": PERSON},
            "parent": parent,
            "url": f"https://app.notion.com/p/{page_id.replace('-', '')}",
            "properties": {"Company": {"id": "title", "type": "title", "title": []}},
        }
    )
    edit_page(server, page_id, minute, title)
    return page_id


def edit_page(server, page_id: str, minute: str, title: tuple[str, ...] = ()) -> None:
    """Give the page ``page_id`` the title whose rich text has the parts of ``title``, in
    an edit of EDITOR at ``minute`` of 2026-12-18."""
    [page] = [page for page in server.pages if page["id"] == page_id]
    page["last_edited_time"] = f"2026-12-18T{minute}:00.000Z"
    page["last_edited_by"] = {"object": "user", "id": EDITOR}
    page["properties"]["Company"]["title"] = [
        {"type": "text", "text": {"content": part}, "plain_text": part} for part in title
    ]


def meets(found: dict, condition: dict) -> bool:
    """Whether the page or the data source ``found`` meets the timestamp filter
    ``condition`` of a query, or each filter of its ``and``."""
    if "and" in condition:
        return all(meets(found, part) for part in condition["and"])
    timestamp = condition["timestamp"]
    [(bound, value)] = condition[timestamp].items()
    compare = {"on_or_after": ge, "before": lt}[bound]
    return compare(datetime.fromisoformat(found[timestamp]), datetime.fromisoformat(value))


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


@pytest.fixture
async def public_connection(notion, druks_client):
    set_endpoint("https://druks.example")
    await notion.Notion.connect({"client_id": "client", "client_secret": "secret"})
    return notion.Notion


async def sign_in(
    http: httpx.AsyncClient, notion_api, *, workspace_id: str = "team", user_id: str = PERSON
) -> httpx.URL:
    consent = await http.get("/api/oauth/notion/connect")
    url = httpx.URL(consent.headers["location"])
    bot = {
        "workspace_id": workspace_id,
        "workspace_name": "Acme",
        "owner": {"type": "user", "user": {"id": user_id, "name": "Ana Lima"}},
    }
    notion_api.answers = [
        httpx.Response(200, json={"access_token": "first", "refresh_token": "refresh-1"}),
        httpx.Response(200, json={"type": "bot", "bot": bot}),
    ]
    page = await http.get("/api/oauth/callback", params={"state": url.params["state"], "code": "c"})
    assert page.status_code == 200, page.text
    return url


@pytest.fixture
def clock(notion, monkeypatch):
    """The clock of the Notion client, at 10:31:20 of 2026-12-18 until a test moves it."""
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 18, 10, 31, 20, tzinfo=UTC)
    monkeypatch.setattr(notion.client, "datetime", clock)
    return clock


@pytest.fixture
def notion_server(client, clock):
    """Notion on this host, which ``client`` reaches with real HTTP. It answers Search and
    Query a data source from the data sources and the pages that a test adds or edits, one
    page of results at a time."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if path == "/v1/search":
                results = [
                    found
                    for found in [*self.server.data_sources, *self.server.pages]
                    if found["object"] == body["filter"]["value"]
                ]
            else:
                data_source_id = path.removeprefix("/v1/data_sources/").removesuffix("/query")
                [sort] = body["sorts"]
                # A wiki holds databases beside its pages, and gives their data sources
                # unless result_type is page. Notion gives the results of one minute in no
                # set order. The fake gives the newest first.
                results = sorted(
                    (
                        found
                        for found in reversed([*self.server.data_sources, *self.server.pages])
                        if found.get("database_parent", found["parent"]).get("data_source_id")
                        == data_source_id
                        and found["object"] == body.get("result_type", found["object"])
                        and meets(found, body["filter"])
                    ),
                    key=itemgetter(sort["timestamp"]),
                    reverse=sort["direction"] == "descending",
                )
            start = int(body.get("start_cursor", 0))
            end = start + body["page_size"]
            content = json.dumps(
                {
                    "object": "list",
                    "results": results[start:end],
                    "next_cursor": str(end) if end < len(results) else None,
                    "has_more": end < len(results),
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.data_sources, server.pages = [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client.url = f"http://127.0.0.1:{server.server_port}"
    yield server
    server.shutdown()
    server.server_close()


async def test_the_code_exchange_and_refresh_send_json_with_http_basic(
    public_connection, druks_client, druks_db, notion_api
):
    url = await sign_in(druks_client, notion_api)
    assert str(url).startswith(f"{API}/v1/oauth/authorize?")
    assert url.params["owner"] == "user"
    assert url.params["client_id"] == "client"
    assert url.params["response_type"] == "code"
    assert url.params["redirect_uri"] == "https://druks.example/api/oauth/callback"
    assert "scope" not in url.params

    owner = await Account.get_default(druks_db)
    [connection] = await public_connection.list_for_account(owner)
    notion_api.answers = [
        httpx.Response(200, json={"access_token": "second", "refresh_token": "refresh-2"})
    ]
    assert await connection.get_access_token() == "second"
    assert (await connection.row.get_grant())["refresh_token"] == "refresh-2"

    exchange, identity, refresh = notion_api.requests
    for request in (exchange, refresh):
        assert (request.method, str(request.url)) == ("POST", f"{API}/v1/oauth/token")
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["Notion-Version"] == "2026-12-01"
        assert request.headers["Authorization"] == "Basic Y2xpZW50OnNlY3JldA=="
    assert json.loads(exchange.content) == {
        "grant_type": "authorization_code",
        "code": "c",
        "redirect_uri": url.params["redirect_uri"],
    }
    assert json.loads(refresh.content) == {
        "grant_type": "refresh_token",
        "refresh_token": "refresh-1",
    }
    assert (identity.method, str(identity.url)) == ("GET", f"{API}/v1/users/me")
    assert identity.headers["Authorization"] == "Bearer first"


async def test_the_card_keeps_one_sign_in_per_workspace_and_user(
    public_connection, druks_client, notion_api
):
    await sign_in(druks_client, notion_api)
    [first] = (await druks_client.get("/api/oauth/connections")).json()
    assert first["identity"]["login"] == "Ana Lima (Acme)"

    await sign_in(druks_client, notion_api)
    await sign_in(druks_client, notion_api, workspace_id="personal")
    await sign_in(druks_client, notion_api, user_id=EDITOR)
    connections = (await druks_client.get("/api/oauth/connections")).json()
    assert len(connections) == 3
    assert connections[0]["id"] == first["id"]
    assert {row["identity"]["subject"] for row in connections} == {
        f"team:{PERSON}",
        f"personal:{PERSON}",
        f"team:{EDITOR}",
    }


@pytest.mark.parametrize(
    "answer",
    [
        refused(401, "unauthorized", "Token expired."),
        httpx.Response(200, json={"bot": {"workspace_id": "team", "owner": {"type": "workspace"}}}),
        httpx.Response(200, json={"bot": {"owner": {"type": "user", "user": {"id": PERSON}}}}),
    ],
    ids=["unauthorized", "no user", "no workspace"],
)
async def test_a_sign_in_needs_both_the_workspace_and_the_user(notion, notion_api, answer):
    notion_api.answers = [answer]
    with pytest.raises(OauthExchangeError):
        await notion.Notion.Authentication.get_identity("first")


async def test_a_call_without_a_sign_in_needs_the_shared_token(public_connection):
    with pytest.raises(ServiceNotConnectedError, match="holds no API key"):
        await public_connection.get_client()


async def test_a_card_with_only_a_configured_api_key_refuses_sign_in(
    notion, druks_db, druks_client
):
    set_endpoint("https://druks.example")
    services = {"notion": {"api_key": TOKEN}}
    configure_settings(get_settings().model_copy(update={"services": services}))
    await notion.Notion.sync_configuration(druks_db)
    client = await notion.Notion.get_client()
    assert client.auth.token == TOKEN

    response = await druks_client.get("/api/oauth/notion/connect")
    assert response.status_code == 409
    assert "Nobody signs in to Notion on this Druks." in response.text


async def test_a_chat_gets_only_a_personal_token(
    public_connection, druks_client, druks_db, notion_api
):
    await sign_in(druks_client, notion_api)
    owner = await Account.get_default(druks_db)
    [connection] = await list_connections(druks_db, owner, ["notion"])
    notion_api.answers = [
        httpx.Response(200, json={"access_token": "personal", "refresh_token": "refresh-2"}),
        httpx.Response(200, json={"bot": {"workspace_name": "Acme"}}),
    ]
    token, _ = await connection.row.issue_token((), name="notion")
    assert (await connection.service.get_host(), token) == ("api.notion.com", "personal")

    await public_connection.connect({"api_key": TOKEN})
    assert not await list_connections(druks_db, owner, ["notion"])


async def test_a_step_reads_the_page_as_its_actor(
    public_connection, druks_client, druks_db, notion_api, manifests, direct_steps
):
    bind_ambient_session(druks_db)
    (manifests / "leads.yaml").write_text("""
apiVersion: druks/v1
kind: App
name: leads
records:
  - name: Lead
    fields:
      - {name: page_id, type: text, key: true}
      - {name: owner, type: user}
    saves: {onEvent: {notion.page_created: {}}}
workflows:
  - name: read_lead
    record: Lead
    runs: {onRecordAdd: true}
    steps:
      - name: read
        call: notion.read_page
        actor: owner
        access: [notion]
        with: {page_id: "{{ record.page_id }}"}
        outputs: [{name: url, type: text}]
    outputs: [{name: url}]
""")
    load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    await sign_in(druks_client, notion_api)
    owner = await Account.get_default(druks_db)
    [connection] = await public_connection.list_for_account(owner)
    connection.row.apps = ["leads"]
    await druks_db.flush()
    event = {"page_id": PAGE["id"], "sign_in": connection.id}
    [start] = await EventDelivery.list_event_starts(druks_db, "notion.page_created", event)
    workflow = get_workflow(start["workflow"])
    lead = await druks_db.get(workflow.subject, start["row"])
    caller = await Account.get_or_create(druks_db, "bo@example.com")
    run = await seed_run(druks_db, kind=workflow.kind, subject=lead, account_id=caller.id)
    instance, inputs = _bind_instance(workflow, lead.identity, start["inputs"], account=caller)
    instance._workflow_id = run.id
    notion_api.answers = [
        httpx.Response(200, json={"access_token": "owner-token", "refresh_token": "refresh-2"}),
        httpx.Response(200, json=PAGE),
        listed(),
    ]

    assert await instance.run_multistep(**inputs) == {"url": PAGE["url"]}
    page, blocks = notion_api.requests[-2:]
    assert page.headers["Authorization"] == blocks.headers["Authorization"] == "Bearer owner-token"


@pytest.mark.parametrize(
    ("workspace_name", "facts"),
    [("Acme", {"workspace_name": "Acme"}), (None, {})],
    ids=["named", "no name"],
)
async def test_the_card_names_the_workspace_of_the_connection(
    notion, notion_api, workspace_name, facts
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

    assert await notion.Notion.verify(notion.Notion.settings_model(api_key=TOKEN)) == facts

    [request] = notion_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/v1/users/me")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(401, "unauthorized", "API token is invalid."),
            "Notion refused the token. Connect Notion again in Settings → Connections.",
        ),
        (
            refused(503, "service_unavailable", "Notion is unavailable."),
            f"Notion answered GET {API}/v1/users/me with HTTP 503: service_unavailable: "
            "Notion is unavailable.",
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

    assert str(raised.value) == reason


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


async def test_page_content_gives_plain_values_under_the_names_of_the_page(client, notion_api):
    properties = {
        "Topic": {"type": "title", "title": [{"plain_text": "A "}, {"plain_text": "tour"}]},
        "Notes": {"type": "rich_text", "rich_text": [{"plain_text": "On foot"}]},
        "Progress": {"type": "status", "status": {"name": "Open"}},
        "Area": {"type": "select", "select": {"name": "North"}},
        "Guide": {"type": "select", "select": None},
        "Stops": {"type": "multi_select", "multi_select": [{"name": "Inn"}, {"name": "Hill"}]},
        "Hosts": {
            "type": "people",
            "people": [{"id": PERSON}, {"id": EDITOR, "person": {"email": "bo@example.org"}}],
        },
        "Routes": {"type": "relation", "relation": [{"id": "route-1"}, {"id": "route-2"}]},
        "Cost": {"type": "number", "number": 0},
        "Sold out": {"type": "checkbox", "checkbox": False},
        "Map": {"type": "url", "url": "https://example.org/map"},
        "Contact": {"type": "email", "email": "inn@example.org"},
        "Photos": {
            "type": "files",
            "files": [
                {"type": "file", "file": {"url": "https://example.org/a.jpg"}},
                {"type": "external", "external": {"url": "https://example.org/b.jpg"}},
            ],
        },
    }
    notion_api.answers = [
        httpx.Response(200, json={**PAGE, "properties": properties}),
        httpx.Response(200, json={"id": PERSON, "person": {"email": "ana@example.org"}}),
        listed(),
    ]

    page = await client.read_page("page-1")

    assert page == {
        "properties": {
            "Topic": "A tour",
            "Notes": "On foot",
            "Progress": "Open",
            "Area": "North",
            "Guide": None,
            "Stops": ["Inn", "Hill"],
            "Hosts": ["ana@example.org", "bo@example.org"],
            "Routes": ["route-1", "route-2"],
            "Cost": 0,
            "Sold out": False,
            "Map": "https://example.org/map",
            "Contact": "inn@example.org",
            "Photos": ["https://example.org/a.jpg", "https://example.org/b.jpg"],
        },
        "body": "",
        "url": PAGE["url"],
        "edited_at": PAGE["last_edited_time"],
        "is_trashed": False,
    }
    assert notion_api.requests[1].url == f"{API}/v1/users/{PERSON}"


async def test_page_content_reads_the_whole_relation_when_the_page_gives_only_part(
    client, notion_api
):
    relation = {"id": "links", "type": "relation", "relation": [{"id": "first"}], "has_more": True}
    page = {**PAGE, "properties": {"Routes": relation}}
    notion_api.answers = [
        httpx.Response(200, json=page),
        listed({"relation": {"id": "first"}}, next_cursor="more"),
        listed({"relation": {"id": "last"}}),
        listed(),
    ]

    answer = await client.read_page("page-1")

    assert answer["properties"]["Routes"] == ["first", "last"]
    assert notion_api.requests[1].url.path == "/v1/pages/page-1/properties/links"


async def test_page_content_fails_when_notion_gives_no_email(notion, client, notion_api):
    properties = {"Hosts": {"type": "people", "people": [{"id": PERSON}]}}
    notion_api.answers = [
        httpx.Response(200, json={**PAGE, "properties": properties}),
        httpx.Response(200, json={"id": PERSON, "person": {}}),
    ]

    with pytest.raises(notion.NotionError, match="Hosts.*User information with email addresses"):
        await client.read_page("page-1")


async def test_a_date_uses_its_offset_its_zone_or_the_installation_zone(client, notion_api):
    configure_settings(get_settings().model_copy(update={"timezone": "Europe/Madrid"}))
    dates = {
        "Day": {"start": "2026-07-12", "end": None, "time_zone": None},
        "Visit": {
            "start": "2026-03-07T10:00:00",
            "end": "2026-03-08T10:00:00",
            "time_zone": "America/New_York",
        },
        "Meet": {"start": "2026-07-12T10:00:00+05:30", "end": None, "time_zone": None},
        "Return": None,
    }
    properties = {name: {"type": "date", "date": date} for name, date in dates.items()}
    notion_api.answers = [httpx.Response(200, json={**PAGE, "properties": properties}), listed()]

    page = await client.read_page("page-1")

    assert page["properties"] == {
        "Day": "2026-07-12T00:00:00+02:00",
        "Day_end": None,
        "Visit": "2026-03-07T10:00:00-05:00",
        "Visit_end": "2026-03-08T10:00:00-04:00",
        "Meet": "2026-07-12T10:00:00+05:30",
        "Meet_end": None,
        "Return": None,
        "Return_end": None,
    }


async def test_the_body_reads_each_page_of_blocks_and_children_in_order(client, notion_api):
    heading = {
        **HEADING,
        "has_children": True,
        "heading_2": {"rich_text": [{"plain_text": "A "}, {"plain_text": "tour"}]},
    }
    paragraph = {**PARAGRAPH, "has_children": False}
    notion_api.answers = [
        httpx.Response(200, json=PAGE),
        listed(heading, next_cursor="more"),
        listed({**paragraph, "paragraph": {"rich_text": [{"plain_text": "End"}]}}),
        listed({"type": "divider", "divider": {}, "has_children": False}, next_cursor="next"),
        listed(
            {**paragraph, "paragraph": {"rich_text": []}},
            {**paragraph, "paragraph": {"rich_text": [{"plain_text": "Stop"}]}},
        ),
    ]

    page = await client.read_page("page-1")

    assert page["body"] == "A tour\n\nStop\nEnd"
    assert [str(request.url) for request in notion_api.requests] == [
        f"{API}/v1/pages/page-1",
        f"{API}/v1/blocks/page-1/children?page_size=100",
        f"{API}/v1/blocks/page-1/children?page_size=100&start_cursor=more",
        f"{API}/v1/blocks/block-1/children?page_size=100",
        f"{API}/v1/blocks/block-1/children?page_size=100&start_cursor=next",
    ]


async def test_a_step_reads_a_property_by_name_and_checks_the_trash(client, notion_api, manifests):
    path = manifests / "read-trip-page.yaml"
    path.write_text("""
apiVersion: druks/v1
kind: Workflow
name: read-trip-page
runs: {onDemand: true}
inputs:
  - {name: page_id, type: text}
steps:
  - name: read
    call: notion.read_page
    with:
      page_id: "{{ workflow.page_id }}"
    outputs:
      - {name: title, type: text, from: properties.Trip no. 1}
      - {name: is_trashed, type: boolean}
  - name: label
    outputs:
      - name: subject
        value: "{{ workflow.title }}{% if workflow.is_trashed %} (trash){% endif %}"
""")
    manifest = check_manifests([path])[path]
    workflow = loader.declare_workflow_file(manifest, ManifestSet())()
    workflow.account = SimpleNamespace(local_timezone="UTC")
    properties = {"Trip no. 1": {"type": "title", "title": [{"plain_text": "Madrid"}]}}
    page = {**PAGE, "properties": properties, "in_trash": True}
    notion_api.answers = [httpx.Response(200, json=page), listed()]

    read = await workflow.try_step("read", {"workflow": {"page_id": "page-1"}})
    label = await workflow.try_step("label", {"workflow": read["answer"]})

    assert label == {"answer": {"subject": "Madrid (trash)"}}
    assert notion_api.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"


def lead(page_id: str, **properties) -> dict:
    """A page of a data source, as a query gives it."""
    return {
        "object": "page",
        "id": page_id,
        "url": f"https://app.notion.com/p/{page_id}",
        "properties": properties,
    }


async def test_list_pages_gives_the_named_properties_of_each_page_of_the_list(client, notion_api):
    visit = {"start": "2026-07-12T10:00:00+02:00", "end": "2026-07-13T10:00:00+02:00"}
    ana = lead(
        "page-1",
        Name={"type": "title", "title": [{"plain_text": "Ana Lima"}]},
        Email={"type": "email", "email": "ana@example.org"},
        Visit={"type": "date", "date": {**visit, "time_zone": None}},
    )
    bo = lead(
        "page-2",
        Name={"type": "title", "title": [{"plain_text": "Bo Chen"}]},
        Email={"type": "email", "email": None},
        Visit={"type": "date", "date": None},
    )
    notion_api.answers = [listed(ana, bo)]

    answer = await client.list_pages(
        "source/1", {"name": "Name", "email": "Email", "visit": "Visit"}
    )

    assert answer == {
        "pages": [
            {
                "page_id": "page-1",
                "url": "https://app.notion.com/p/page-1",
                "name": "Ana Lima",
                "email": "ana@example.org",
                "visit": visit["start"],
                "visit_end": visit["end"],
            },
            {
                "page_id": "page-2",
                "url": "https://app.notion.com/p/page-2",
                "name": "Bo Chen",
                "email": None,
                "visit": None,
                "visit_end": None,
            },
        ]
    }
    [query] = notion_api.requests
    assert str(query.url) == (
        f"{API}/v1/data_sources/source%2F1/query"
        "?filter_properties=Name&filter_properties=Email&filter_properties=Visit"
    )
    assert json.loads(query.content) == {"result_type": "page", "page_size": 100}


SCORE = {"type": "number", "number": 4}


@pytest.mark.parametrize(
    ("names", "properties", "reason"),
    [
        (
            {"score": "a%3Ab"},
            {"Score": SCORE},
            "Notion gives no property with the name 'a%3Ab'",
        ),
        (
            {"score": "Score"},
            {"Score": {"type": "formula", "formula": SCORE}},
            "'Score' is a property of the kind 'formula'",
        ),
        ({"page_id": "Score"}, {"Score": SCORE}, "has 'page_id' two times"),
        (
            {"due_end": "Score", "due": "Due"},
            {"Score": SCORE, "Due": {"type": "date", "date": None}},
            "has 'due_end' two times",
        ),
    ],
    ids=[
        "the ID of a property",
        "a kind that the client does not read",
        "the name of the page ID",
        "the name of the end of a date",
    ],
)
async def test_list_pages_fails_on_a_property_that_it_cannot_give(
    notion, client, notion_api, names, properties, reason
):
    notion_api.answers = [listed(lead("page-1", **properties))]

    with pytest.raises(notion.NotionError, match=reason):
        await client.list_pages("source-1", names)


async def test_a_step_gives_each_page_as_a_row_of_the_record_that_it_lists(
    client, notion_api, manifests
):
    path = manifests / "lead-board.yaml"
    path.write_text("""
apiVersion: druks/v1
kind: App
name: lead_board
records:
  - name: Board
    fields:
      - {name: list, type: text, key: true}
      - {name: leads, type: Lead, many: true}
  - name: Lead
    fields:
      - {name: page_id, type: text, key: true}
      - {name: url, type: text}
      - {name: name, type: text}
workflows:
  - name: import_leads
    record: Board
    runs: {onDemand: true}
    steps:
      - name: import
        call: notion.list_pages
        with:
          data_source_id: "{{ record.list }}"
          properties: {name: Name}
        outputs:
          - {name: leads, from: pages}
""")
    manifest = check_manifests([path])[path]
    loader.declare_app(manifest, ManifestSet())
    declared = loader.declare_workflows(get_app("lead_board"), manifest, ManifestSet())
    workflow = declared["lead_board.import_leads"]()
    workflow.account = SimpleNamespace(local_timezone="UTC")
    notion_api.answers = [
        listed(lead("page-1", Name={"type": "title", "title": [{"plain_text": "Ana Lima"}]}))
    ]

    imported = await workflow.try_step("import", {"record": {"list": "source-1"}})

    lead_row = {"page_id": "page-1", "url": "https://app.notion.com/p/page-1", "name": "Ana Lima"}
    assert imported == {"answer": {"leads": [lead_row]}}


async def test_the_first_poll_gives_no_page_and_the_next_gives_each_page_created_after_it(
    client, notion_server
):
    leads = add_data_source(notion_server, LEADS)
    add_page(notion_server, leads, "10:30")
    add_page(notion_server, leads, "10:31")

    position, items = await client.list_new_pages(None)

    assert items == []
    # The first new page has the minute of the first poll, as the page before it has.
    added = [add_page(notion_server, leads, "10:31"), add_page(notion_server, leads, "10:32")]
    # Druks keeps the position as JSON.
    _, items = await client.list_new_pages(json.loads(json.dumps(position)))
    assert [item["page_id"] for item in items] == added


async def test_a_poll_gives_the_new_pages_of_each_database_and_database_keeps_one_database(
    notion, client, notion_server, monkeypatch
):
    # Two results a page, so that Search gives the three data sources on two pages.
    monkeypatch.setattr(notion.client, "PAGE_SIZE", 2)
    inbound, outbound = add_data_source(notion_server, LEADS), add_data_source(notion_server, LEADS)
    tasks = add_data_source(notion_server, TASKS)
    position, _ = await client.list_new_pages(None)
    lead = add_page(notion_server, inbound, "10:32", title=("Ana ", "Lima"))
    add_page(notion_server, None, "10:32")
    task = add_page(notion_server, tasks, "10:33")
    called = add_page(notion_server, outbound, "10:34")

    _, items = await client.list_new_pages(position)

    assert [(item["page_id"], item["database_id"]) for item in items] == [
        (lead, LEADS),
        (task, TASKS),
        (called, LEADS),
    ]
    assert items[0] == {
        "page_id": lead,
        "database_id": LEADS,
        "title": "Ana Lima",
        "url": f"https://app.notion.com/p/{lead.replace('-', '')}",
        "created_by": PERSON,
        "created_at": "2026-12-18T10:32:00.000Z",
    }
    # The URL of a database holds its ID without dashes.
    _, items = await client.list_new_pages(position, database=LEADS.replace("-", ""))
    assert [item["page_id"] for item in items] == [lead, called]
    # An empty ID fails as a wrong one does, and does not watch each database.
    with pytest.raises(ValueError):
        await client.list_new_pages(position, database="")


async def test_a_page_that_moves_to_another_database_during_a_poll_comes_once(
    client, notion_server
):
    leads, tasks = add_data_source(notion_server, LEADS), add_data_source(notion_server, TASKS)
    position, _ = await client.list_new_pages(None)
    page_id = add_page(notion_server, leads, "10:32")
    # The query of leads finds the page, which then moves, and the query of tasks finds it too.
    moved = {"type": "data_source_id", "data_source_id": tasks["id"], "database_id": TASKS}
    notion_server.pages.append({**notion_server.pages[-1], "parent": moved})

    _, items = await client.list_new_pages(position)

    assert [(item["page_id"], item["database_id"]) for item in items] == [(page_id, TASKS)]


async def test_a_wiki_gives_its_new_pages_and_not_its_new_databases(client, notion_server):
    wiki = add_data_source(notion_server, WIKI)
    position, _ = await client.list_new_pages(None)
    add_data_source(notion_server, TASKS, minute="10:32", wiki=wiki)
    page = add_page(notion_server, wiki, "10:33")

    _, items = await client.list_new_pages(position)

    assert [item["page_id"] for item in items] == [page]


async def test_a_poll_that_gives_each_new_page_goes_on_from_the_minute_before_it(
    client, notion_server, clock
):
    leads = add_data_source(notion_server, LEADS)
    position, _ = await client.list_new_pages(None)
    clock.now.return_value = datetime(2026, 12, 18, 10, 40, 20, tzinfo=UTC)
    position, _ = await client.list_new_pages(position)
    # A query shows this page of the minute before the poll only after the poll.
    late = add_page(notion_server, leads, "10:39")
    # The workspace shares the database of tasks after the poll.
    tasks = add_data_source(notion_server, TASKS)
    add_page(notion_server, tasks, "10:35")
    added = add_page(notion_server, tasks, "10:41")

    _, items = await client.list_new_pages(position)

    assert [item["page_id"] for item in items] == [late, added]


async def test_a_burst_over_the_limit_comes_in_order_over_several_polls_each_page_once(
    client, notion_server, clock
):
    leads, tasks = add_data_source(notion_server, LEADS), add_data_source(notion_server, TASKS)
    position, _ = await client.list_new_pages(None)
    # Leads gives more pages than one page of results holds.
    burst = [add_page(notion_server, leads, "10:32") for _ in range(80)]
    burst += [add_page(notion_server, tasks, "10:32") for _ in range(20)]
    burst += [add_page(notion_server, leads, "10:33") for _ in range(40)]
    # The polls come after the burst, so the minute before each poll is past the pages that
    # a poll leaves for the next one.
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)

    position, first = await client.list_new_pages(position)
    # A page of the minute in which the first poll stopped. Notion gives it before the
    # pages of that minute that the first poll gave.
    burst.append(add_page(notion_server, leads, "10:32"))
    position, second = await client.list_new_pages(position)
    position, third = await client.list_new_pages(position)

    assert [len(first), len(second), len(third)] == [50, 50, 41]
    given = first + second + third
    assert sorted(item["page_id"] for item in given) == sorted(burst)
    assert [item["created_at"] for item in given] == sorted(item["created_at"] for item in given)
    assert await client.list_new_pages(position) == (position, [])


async def test_the_first_poll_of_edits_gives_no_page_and_the_next_gives_each_page_edited_after_it(
    client, notion_server, clock
):
    leads = add_data_source(notion_server, LEADS)
    edited = add_page(notion_server, leads, "10:20")
    add_page(notion_server, leads, "10:29")

    position, items = await client.list_edited_pages(None)

    assert items == []
    edit_page(notion_server, edited, "10:33")
    added = add_page(notion_server, leads, "10:32")
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)
    # Druks keeps the position as JSON.
    _, items = await client.list_edited_pages(json.loads(json.dumps(position)))
    assert [item["page_id"] for item in items] == [added, edited]


async def test_the_first_poll_with_include_existing_gives_each_page_once_then_goes_on_from_it(
    client, notion_server, clock
):
    leads, tasks = add_data_source(notion_server, LEADS), add_data_source(notion_server, TASKS)
    existing = [add_page(notion_server, leads, "10:10") for _ in range(120)]
    existing += [add_page(notion_server, tasks, "10:10") for _ in range(20)]
    existing.append(add_page(notion_server, tasks, "10:29"))
    late = add_page(notion_server, leads, "10:30")

    position, first = await client.list_edited_pages(None, include_existing=True)
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)
    _, second = await client.list_edited_pages(position, include_existing=True)

    assert sorted(item["page_id"] for item in first) == sorted(existing)
    assert [item["edited_at"] for item in first] == sorted(item["edited_at"] for item in first)
    assert [item["page_id"] for item in second] == [late]


async def test_an_edit_poll_gives_the_pages_of_each_database_and_database_keeps_one_database(
    notion, client, notion_server, clock, monkeypatch
):
    # Two results a page, so that Search gives the three data sources on two pages.
    monkeypatch.setattr(notion.client, "PAGE_SIZE", 2)
    inbound, outbound = add_data_source(notion_server, LEADS), add_data_source(notion_server, LEADS)
    tasks = add_data_source(notion_server, TASKS)
    position, _ = await client.list_edited_pages(None)
    lead = add_page(notion_server, inbound, "10:20")
    edit_page(notion_server, lead, "10:32", title=("Ana ", "Lima"))
    add_page(notion_server, None, "10:32")
    task = add_page(notion_server, tasks, "10:33")
    called = add_page(notion_server, outbound, "10:34")
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)

    _, items = await client.list_edited_pages(position)

    assert [(item["page_id"], item["database_id"]) for item in items] == [
        (lead, LEADS),
        (task, TASKS),
        (called, LEADS),
    ]
    assert items[0] == {
        "page_id": lead,
        "database_id": LEADS,
        "title": "Ana Lima",
        "url": f"https://app.notion.com/p/{lead.replace('-', '')}",
        "edited_by": EDITOR,
        "edited_at": "2026-12-18T10:32:00.000Z",
    }
    _, items = await client.list_edited_pages(position, database=LEADS.replace("-", ""))
    assert [item["page_id"] for item in items] == [lead, called]
    with pytest.raises(ValueError):
        await client.list_edited_pages(position, database="")


async def test_a_wiki_gives_its_edited_pages_and_not_its_new_databases(
    client, notion_server, clock
):
    wiki = add_data_source(notion_server, WIKI)
    position, _ = await client.list_edited_pages(None)
    add_data_source(notion_server, TASKS, minute="10:32", wiki=wiki)
    page = add_page(notion_server, wiki, "10:33")
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)

    _, items = await client.list_edited_pages(position)

    assert [item["page_id"] for item in items] == [page]


async def test_an_edit_poll_leaves_the_minute_before_it_to_the_next_poll(
    client, notion_server, clock
):
    leads = add_data_source(notion_server, LEADS)
    position, _ = await client.list_edited_pages(None)
    # A query shows this edit of the minute before the first poll only after that poll.
    late = add_page(notion_server, leads, "10:30")
    edited = add_page(notion_server, leads, "10:31")
    clock.now.return_value = datetime(2026, 12, 18, 10, 32, 20, tzinfo=UTC)

    position, second = await client.list_edited_pages(position)
    clock.now.return_value = datetime(2026, 12, 18, 10, 33, 20, tzinfo=UTC)
    position, third = await client.list_edited_pages(position)

    assert [item["page_id"] for item in second] == [late]
    assert [item["page_id"] for item in third] == [edited]
    clock.now.return_value = datetime(2026, 12, 18, 10, 40, 20, tzinfo=UTC)
    assert await client.list_edited_pages(position) == (
        {"minute": "2026-12-18T10:39:00.000Z"},
        [],
    )


async def test_two_edits_of_a_page_in_one_minute_give_its_last_text_once(
    client, notion_server, clock
):
    leads = add_data_source(notion_server, LEADS)
    position, _ = await client.list_edited_pages(None)
    page = add_page(notion_server, leads, "10:32", title=("Draft",))
    clock.now.return_value = datetime(2026, 12, 18, 10, 32, 40, tzinfo=UTC)
    position, during = await client.list_edited_pages(position)
    edit_page(notion_server, page, "10:32", title=("Final",))
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)

    _, items = await client.list_edited_pages(position)

    assert during == []
    assert [(item["page_id"], item["title"]) for item in items] == [(page, "Final")]


async def test_an_edited_page_comes_again_only_after_another_edit(client, notion_server, clock):
    leads = add_data_source(notion_server, LEADS)
    page = add_page(notion_server, leads, "10:20", title=("Ana",))
    position, _ = await client.list_edited_pages(None)
    edit_page(notion_server, page, "10:32", title=("Ana Lima",))
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)
    position, first = await client.list_edited_pages(position)
    clock.now.return_value = datetime(2026, 12, 18, 10, 41, 20, tzinfo=UTC)
    position, unchanged = await client.list_edited_pages(position)
    edit_page(notion_server, page, "10:42", title=("Ana Souza",))
    clock.now.return_value = datetime(2026, 12, 18, 10, 46, 20, tzinfo=UTC)

    _, again = await client.list_edited_pages(position)

    assert [item["title"] for item in first] == ["Ana Lima"]
    assert unchanged == []
    assert [(item["page_id"], item["title"]) for item in again] == [(page, "Ana Souza")]


async def test_a_page_that_moves_to_another_database_during_an_edit_poll_comes_once(
    client, notion_server, clock
):
    leads, tasks = add_data_source(notion_server, LEADS), add_data_source(notion_server, TASKS)
    position, _ = await client.list_edited_pages(None)
    page_id = add_page(notion_server, leads, "10:32")
    # The query of leads finds the page, which then moves, and the query of tasks finds it too.
    moved = {"type": "data_source_id", "data_source_id": tasks["id"], "database_id": TASKS}
    notion_server.pages.append({**notion_server.pages[-1], "parent": moved})
    clock.now.return_value = datetime(2026, 12, 18, 10, 36, 20, tzinfo=UTC)

    _, items = await client.list_edited_pages(position)

    assert [(item["page_id"], item["database_id"]) for item in items] == [(page_id, TASKS)]
