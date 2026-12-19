import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import OauthExchangeError
from pydantic import ValidationError

API = "https://acme.zendesk.com"
TICKETS = "/api/v2/tickets"
TICKET_URL = f"{API}/api/v2/tickets/35436"
TOKEN = "secret-zendesk-access-token"
STAMP = "2026-12-11T09:30:00Z"
TICKET = {"id": 35436, "subject": "Refund for order 1042", "status": "open", "updated_at": STAMP}
NOTE = {"ticket": {"comment": {"body": "Refund sent on December 12.", "public": False}}}
USER = {
    "id": 361223,
    "name": "Ana Lima",
    "email": "ana@acme.example",
    "role": "agent",
    "url": f"{API}/api/v2/users/361223",
}
CONFLICT = "Safe Update prevented the update due to outdated ticket data."
FORBIDDEN = "You do not have access to this page."
CLOSED = "Status: closed prevents ticket update"
INVALID = {
    "error": "RecordInvalid",
    "description": "Record validation errors",
    "details": {"status": [{"type": "invalid", "description": CLOSED}]},
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: support
workflows:
  - name: read_ticket
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s https://acme.zendesk.com/api/v2/tickets/35436 \\
            -H "Authorization: Bearer $ZENDESK_ACCESS_TOKEN"
        secrets: [zendesk.access_token]
"""


def page(key: str, *items, after_cursor: str = "") -> httpx.Response:
    """One page of a list of Zendesk with cursor pagination. Its next link names another host,
    which the client must not follow."""
    body = {
        key: list(items),
        "meta": {"has_more": bool(after_cursor), "after_cursor": after_cursor or None},
        "links": {"next": f"https://elsewhere.example/next?page%5Bafter%5D={after_cursor}"},
    }
    return httpx.Response(200, json=body)


class HelpDesk:
    """A Zendesk account as its list of tickets gives it, newest ticket first, ``page[size]``
    tickets to a page. A cursor is the ID of the last ticket of its page."""

    def __init__(self) -> None:
        self.tickets = {}
        self.requests = []

    def create(self, *ticket_ids: int, **fields) -> None:
        for ticket_id in ticket_ids:
            self.tickets[ticket_id] = {
                "id": ticket_id,
                "url": f"{API}/api/v2/tickets/{ticket_id}.json",
                "subject": f"Order {ticket_id} arrived broken",
                "description": "The box was open.",
                "requester_id": USER["id"],
                "priority": None,
                "status": "new",
                "created_at": STAMP,
                **fields,
            }

    def list_tickets(self, query: dict) -> tuple[int, dict]:
        before = int(query.get("page[after]", [max(self.tickets, default=0) + 1])[0])
        rest = sorted((ticket_id for ticket_id in self.tickets if ticket_id < before), reverse=True)
        listed = rest[: int(query["page[size]"][0])]
        has_more = len(rest) > len(listed)
        return 200, {
            "tickets": [self.tickets[ticket_id] for ticket_id in listed],
            "meta": {"has_more": has_more, "after_cursor": str(listed[-1]) if listed else None},
        }


class ZendeskApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        desk = self.server.desk
        desk.requests.append((self.headers["Host"], self.headers["Authorization"], url.path, query))
        status, answer = desk.list_tickets(query)
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


async def poll(client, position):
    """One poll of the watcher. Its position goes through JSON, as Postgres keeps it."""
    position, tickets = await client.list_new_tickets(position)
    return json.loads(json.dumps(position)), [ticket["ticket_id"] for ticket in tickets]


@pytest.fixture
def zendesk(declared_services):
    # No app of the suite uses Zendesk, so only the tests that need it declare it.
    module = import_module("druks.services.zendesk")
    service_registry.register(module.Zendesk)
    return module


@pytest.fixture
def zendesk_api(monkeypatch):
    """Zendesk: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def card(zendesk, monkeypatch):
    row = SimpleNamespace(identity={"subdomain": "acme", "client_id": "druks"})
    monkeypatch.setattr(zendesk.Zendesk, "get", AsyncMock(return_value=row))
    return row


@pytest.fixture
async def client(zendesk, card, monkeypatch):
    monkeypatch.setattr(zendesk.Zendesk, "get_access_token", AsyncMock(return_value=TOKEN))
    return await zendesk.Zendesk.get_client()


@pytest.fixture
def desk(zendesk, monkeypatch):
    """A Zendesk account behind an HTTP server on this host. A request for the host of the
    account leaves through the transport of httpx for this server, and keeps its Host header."""
    desk = HelpDesk()
    server = ThreadingHTTPServer(("127.0.0.1", 0), ZendeskApi)
    server.desk = desk
    # shutdown() waits up to one poll interval.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    send = httpx.AsyncHTTPTransport.handle_async_request

    async def send_to_the_server(self, request):
        request.url = request.url.copy_with(
            scheme="http", host="127.0.0.1", port=server.server_port
        )
        return await send(self, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send_to_the_server)
    yield desk
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    "subdomain",
    ["https://acme.zendesk.com", "acme.zendesk.com", "acme.example#", "acme:8443"],
    ids=["address", "host", "other host", "port"],
)
def test_the_card_takes_only_the_subdomain_of_an_account(zendesk, subdomain):
    with pytest.raises(ValidationError, match="The subdomain must be only the first part"):
        zendesk.Zendesk.settings_model(
            subdomain=subdomain, client_id="druks", client_secret="secret"
        )


async def test_the_install_opens_the_authorization_page_of_the_account(zendesk, card):
    assert await zendesk.Zendesk.Authentication.get_install_endpoint() == (
        f"{API}/oauth/authorizations/new"
    )


async def test_the_install_keeps_the_user_who_approved_it(zendesk, card, zendesk_api):
    zendesk_api.answers = [httpx.Response(200, json={"user": USER})]

    await zendesk.Zendesk.Authentication.complete_install({"access_token": TOKEN})

    assert card.identity == {
        "subdomain": "acme",
        "client_id": "druks",
        "user_name": "Ana Lima",
        "user_email": "ana@acme.example",
        "user_role": "agent",
    }
    [request] = zendesk_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/api/v2/users/me")
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_install_fails_when_zendesk_refuses_the_access_token(zendesk, card, zendesk_api):
    zendesk_api.answers = [httpx.Response(401, json={"error": "Couldn't authenticate you"})]

    with pytest.raises(OauthExchangeError) as raised:
        await zendesk.Zendesk.Authentication.complete_install({"access_token": TOKEN})

    assert str(raised.value) == (
        "OAuth exchange for 'zendesk' failed: Zendesk answered GET "
        f"{API}/api/v2/users/me with HTTP 401: Couldn't authenticate you. Connect it again."
    )


async def test_the_install_fails_when_zendesk_gives_no_answer(zendesk, card, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(OauthExchangeError) as raised:
        await zendesk.Zendesk.Authentication.complete_install({"access_token": TOKEN})

    assert str(raised.value) == (
        "OAuth exchange for 'zendesk' failed: Druks could not reach Zendesk. Connect it again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_zendesk_its_json_with_the_access_token(client, zendesk_api):
    comment = {"id": 1274, "body": "My order arrived broken.", "public": True}
    created = {
        "ticket": {
            "subject": "Refund for order 1042",
            "requester": {"name": "Bea Costa", "email": "bea@example.com"},
            "comment": {"body": "Bea asked for a refund on the phone.", "public": False},
        },
    }
    reply = {"ticket": {"status": "pending", "comment": {"body": "Done.", "public": True}}}
    updated = {"ticket": TICKET, "audit": {"id": 2127301143, "events": []}}
    zendesk_api.answers = [
        httpx.Response(200, json={"ticket": TICKET}),
        page("comments", comment),
        httpx.Response(201, json={"ticket": TICKET}),
        httpx.Response(200, json=updated),
        httpx.Response(200, json=updated),
    ]

    assert await client.get_ticket(35436) == {"ticket": TICKET}
    assert await client.list_comments(35436) == [comment]
    assert await client.create_ticket(created, idempotency_key="order-1042") == {"ticket": TICKET}
    assert await client.update_ticket(35436, reply) == updated
    assert await client.update_ticket(35436, NOTE, updated_stamp=STAMP) == updated

    assert [(request.method, request.url) for request in zendesk_api.requests] == [
        ("GET", httpx.URL(TICKET_URL)),
        ("GET", httpx.URL(f"{TICKET_URL}/comments", params={"page[size]": 100})),
        ("POST", httpx.URL(f"{API}/api/v2/tickets")),
        ("PUT", httpx.URL(TICKET_URL)),
        ("PUT", httpx.URL(TICKET_URL)),
    ]
    assert {request.headers["Authorization"] for request in zendesk_api.requests} == {
        f"Bearer {TOKEN}"
    }
    _, _, create, update, safe_update = zendesk_api.requests
    assert create.headers["Idempotency-Key"] == "order-1042"
    assert [json.loads(request.content) for request in (create, update, safe_update)] == [
        created,
        reply,
        {"ticket": {**NOTE["ticket"], "safe_update": True, "updated_stamp": STAMP}},
    ]


async def test_a_search_asks_the_host_of_the_account_for_the_page_after_each_cursor(
    client, zendesk_api
):
    older = {**TICKET, "id": 35435}
    cursor = "eyJvIjoiY3JlYXRlZF9hdCIsInYiOiJaQUFBQUFBQUFBQUEifQ=="
    zendesk_api.answers = [page("results", older, after_cursor=cursor), page("results", TICKET)]

    assert await client.search_tickets("status:open requester:bea@example.com") == [older, TICKET]

    search = {
        "query": "status:open requester:bea@example.com",
        "filter[type]": "ticket",
        "page[size]": 1000,
    }
    assert [request.url for request in zendesk_api.requests] == [
        httpx.URL(f"{API}/api/v2/search/export", params=search),
        httpx.URL(f"{API}/api/v2/search/export", params={**search, "page[after]": cursor}),
    ]


@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.create_ticket(
            {"ticket": {"subject": "Refund", "comment": {"body": "Refund sent."}}},
            idempotency_key="order-1042",
        ),
        lambda client: client.update_ticket(
            35436, {"ticket": {"comment": {"body": "Refund sent."}}}, updated_stamp=STAMP
        ),
    ],
    ids=["create", "update"],
)
async def test_a_comment_that_does_not_say_public_is_not_sent(client, zendesk_api, call):
    with pytest.raises(ValueError, match='Add "public": false for an internal note'):
        await call(client)

    assert not zendesk_api.requests


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(409, json={"error": "UpdateConflict", "description": CONFLICT}),
            f"HTTP 409: UpdateConflict: {CONFLICT}",
        ),
        (
            httpx.Response(403, json={"error": "Forbidden", "description": FORBIDDEN}),
            f"HTTP 403: Forbidden: {FORBIDDEN}",
        ),
        (
            httpx.Response(422, json=INVALID),
            f"HTTP 422: RecordInvalid: Record validation errors: status: {CLOSED}",
        ),
        (
            httpx.Response(429, headers={"Retry-After": "7"}, text="Too many requests"),
            "HTTP 429: Too Many Requests",
        ),
    ],
    ids=["safe update conflict", "missing permission", "invalid field", "rate limit"],
)
async def test_a_refused_call_raises_the_error_of_zendesk(
    zendesk, client, zendesk_api, answer, reason
):
    zendesk_api.answers = [answer]

    with pytest.raises(zendesk.ZendeskError) as raised:
        await client.update_ticket(35436, NOTE, updated_stamp=STAMP)

    assert str(raised.value) == f"Zendesk answered PUT {TICKET_URL} with {reason}"


def test_a_step_of_an_app_file_takes_the_access_token_of_zendesk(zendesk, tmp_path):
    app_file = tmp_path / "support.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])


async def test_after_the_first_poll_each_new_ticket_comes_once_as_its_event(client, desk):
    desk.create(35435)
    position, tickets = await poll(client, None)
    desk.create(35436, subject="Refund for order 1042", priority="urgent")
    desk.create(35437)

    position, events = await client.list_new_tickets(position)

    assert tickets == []
    assert events[0] == {
        "ticket_id": "35436",
        "subject": "Refund for order 1042",
        "requester": "361223",
        "priority": "urgent",
        "status": "new",
        "url": f"{API}/agent/tickets/35436",
        "created_at": STAMP,
    }
    assert [event["ticket_id"] for event in events] == ["35436", "35437"]

    # A change of a ticket gives nothing, and a deleted ticket leaves the list.
    desk.tickets[35436]["status"] = "pending"
    del desk.tickets[35437]
    desk.create(35438)
    _, tickets = await poll(client, position)

    assert tickets == ["35438"]
    # The list holds the tickets of each support type, at the host of the account.
    scope = {"sort": ["-id"], "support_type_scope": ["all"]}
    assert desk.requests == [
        ("acme.zendesk.com", f"Bearer {TOKEN}", TICKETS, scope | {"page[size]": ["1"]}),
        ("acme.zendesk.com", f"Bearer {TOKEN}", TICKETS, scope | {"page[size]": ["100"]}),
        ("acme.zendesk.com", f"Bearer {TOKEN}", TICKETS, scope | {"page[size]": ["100"]}),
    ]


async def test_the_first_poll_of_an_account_with_no_ticket_gives_its_first_ticket_next(
    client, desk
):
    position, _ = await poll(client, None)
    desk.create(1)

    _, tickets = await poll(client, position)

    assert tickets == ["1"]


async def test_a_burst_over_the_limit_comes_over_several_polls_in_order_and_once(client, desk):
    position, _ = await poll(client, None)
    desk.create(*range(1, 121))

    position, first = await poll(client, position)
    desk.create(121)
    position, second = await poll(client, position)
    position, third = await poll(client, position)
    _, fourth = await poll(client, position)

    assert first + second + third == [str(ticket_id) for ticket_id in range(1, 122)]
    assert (len(first), len(second), fourth) == (50, 50, [])


async def test_a_poll_reads_the_newest_thousand_tickets_and_misses_the_older_ones(client, desk):
    position, _ = await poll(client, None)
    desk.create(*range(1, 1011))

    position, tickets = await poll(client, position)

    assert tickets == [str(ticket_id) for ticket_id in range(11, 61)]
    assert len(desk.requests) == 11
