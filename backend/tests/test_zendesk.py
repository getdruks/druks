import json
import logging
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.manifests.events import list_events
from druks.registry import service_registry
from druks.services import OauthExchangeError
from pydantic import ValidationError

API = "https://acme.zendesk.com"
EXPORT = "/api/v2/incremental/tickets/cursor"
# 2026-12-18T09:00:00Z, when the clock of a fake account starts.
START = 1_797_584_400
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


def stamp(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class HelpDesk:
    """A Zendesk account as its cursor-based ticket export gives it. The export lists each
    ticket once, at its last change, oldest change first, ``page_size`` tickets to a page. It
    leaves out the changes of the last minute of ``clock``. A cursor names the last ticket of
    its page, until the account forgets it. ``refusals`` gives the status that refuses an
    export, by the number of the export."""

    def __init__(self) -> None:
        self.clock = START
        self.page_size = 1000
        self.tickets = {}
        self.cursors = {}
        self.refusals = {}
        self.requests = []

    def create(self, *ticket_ids: int, **fields) -> None:
        for ticket_id in ticket_ids:
            self.clock += 1
            self.tickets[ticket_id] = {
                "id": ticket_id,
                "url": f"{API}/api/v2/tickets/{ticket_id}.json",
                "subject": f"Order {ticket_id} arrived broken",
                "description": "The box was open.",
                "requester_id": USER["id"],
                "priority": None,
                "status": "new",
                "created_at": stamp(self.clock),
                "updated_at": stamp(self.clock),
                "generated_timestamp": self.clock,
                **fields,
            }

    def change(self, ticket_id: int, **fields) -> None:
        """A comment, or the new values ``fields``, moves the ticket to the end of the export."""
        self.clock += 1
        self.tickets[ticket_id].update(
            fields, updated_at=stamp(self.clock), generated_timestamp=self.clock
        )

    def later(self) -> None:
        """Five minutes pass, as between two polls."""
        self.clock += 300

    def export(self, query: dict) -> tuple[int, dict]:
        status = self.refusals.get(len(self.requests))
        if status:
            return status, {"error": "Refused", "description": f"The test refuses with {status}."}
        if "cursor" in query:
            after = self.cursors.get(query["cursor"][0])
            if not after:
                # Zendesk documents no answer for a cursor that it no longer has, so the fake
                # answers with a client error.
                return 422, {"error": "InvalidValue", "description": "The cursor is not valid."}
        else:
            # Each ticket has an ID above 0, so the export starts with the second start_time.
            after = (int(query["start_time"][0]), 0)
        changes = sorted(
            (ticket["generated_timestamp"], ticket_id)
            for ticket_id, ticket in self.tickets.items()
            if ticket["generated_timestamp"] <= self.clock - 60
        )
        rest = [change for change in changes if change > after]
        listed = rest[: self.page_size]
        cursor = f"cursor-{len(self.cursors) + 1}"
        self.cursors[cursor] = listed[-1] if listed else after
        return 200, {
            "tickets": [self.tickets[ticket_id] for _, ticket_id in listed],
            "after_cursor": cursor,
            "after_url": f"{API}{EXPORT}?cursor={cursor}",
            "before_cursor": None,
            "before_url": None,
            "end_of_stream": len(rest) <= self.page_size,
        }


class ZendeskApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        desk = self.server.desk
        desk.requests.append((self.headers["Host"], self.headers["Authorization"], url.path, query))
        status, answer = desk.export(query)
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
    account leaves through the transport of httpx for this server, and keeps its Host header.
    The client reads the clock of the account as the time of now."""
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
    monkeypatch.setattr(zendesk.client, "time", SimpleNamespace(time=lambda: desk.clock))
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


def test_the_editor_offers_the_packaged_watcher_under_zendesk_with_no_sign_in(zendesk):
    # The check binds the call of the packaged file to the client of Zendesk.get_client().
    event = list_events(check_manifests([]))["zendesk.ticket_created"]

    assert (event.service, event.sign_in) == ("Zendesk", None)


async def test_after_the_first_poll_each_new_ticket_comes_once_as_its_event(client, desk):
    desk.create(35435)
    desk.later()
    position, tickets = await poll(client, None)
    desk.create(35436, subject="Refund for order 1042", priority="urgent")
    # A change of a ticket from before the first poll puts it in the export.
    desk.change(35435, status="open")
    desk.create(35437)
    desk.later()

    position, events = await client.list_new_tickets(position)

    assert tickets == []
    assert events[0] == {
        "ticket_id": "35436",
        "subject": "Refund for order 1042",
        "requester": "361223",
        "priority": "urgent",
        "status": "new",
        "url": f"{API}/agent/tickets/35436",
        "created_at": "2026-12-18T09:05:02Z",
    }
    assert [event["ticket_id"] for event in events] == ["35436", "35437"]

    desk.change(35436, status="pending")
    desk.change(35437)
    # A ticket from before the first poll never comes, however often it changes.
    desk.change(35435, status="solved")
    desk.create(35438)
    desk.later()
    _, tickets = await poll(client, position)

    assert tickets == ["35438"]
    # The first poll sends nothing. The next one reads the export from the time of the first
    # poll, and the one after it from the cursor of its last page, at the host of the account.
    assert desk.requests == [
        ("acme.zendesk.com", f"Bearer {TOKEN}", EXPORT, {"start_time": [str(START + 301)]}),
        ("acme.zendesk.com", f"Bearer {TOKEN}", EXPORT, {"cursor": ["cursor-1"]}),
    ]


async def test_a_burst_over_the_limit_comes_over_several_polls_in_order_and_once(client, desk):
    desk.page_size = 40
    position, _ = await poll(client, None)
    desk.create(*range(1, 120))
    desk.later()

    position, first = await poll(client, position)

    # The poll read two pages, and keeps the rest of the second one.
    assert (len(desk.requests), len(position["waiting_tickets"])) == (2, 30)

    # A ticket that waits changes, so the next page gives it again while it still waits.
    desk.change(60, status="open")
    desk.later()
    position, second = await poll(client, position)
    _, third = await poll(client, position)

    assert first + second + third == [str(number) for number in range(1, 120)]
    assert len(desk.requests) == 4


async def test_a_ticket_that_changes_before_the_export_reaches_it_comes_after_the_backlog(
    zendesk, client, desk
):
    desk.page_size = 1
    position, _ = await poll(client, None)
    desk.create(1)
    # Two hours later, six tickets come at once, and a comment moves ticket 1 behind them.
    desk.clock += 2 * zendesk.client.MOST_HIDDEN_SECONDS
    desk.create(2, 3, 4, 5, 6, 7)
    desk.change(1)
    desk.later()
    position, first = await poll(client, position)

    # A poll reads at most three pages.
    assert (first, len(desk.requests)) == (["2", "3", "4"], 3)

    desk.later()
    position, second = await poll(client, position)
    desk.later()
    _, third = await poll(client, position)

    assert (second, third) == (["5", "6", "7"], ["1"])


async def test_a_ticket_that_changes_before_each_poll_comes_when_its_changes_stop(client, desk):
    position, _ = await poll(client, None)
    desk.create(35436, 35437)
    arrivals = []
    # A conversation of messaging changes ticket 35436 in the last minute before six polls.
    for _ in range(6):
        desk.later()
        desk.change(35436)
        position, tickets = await poll(client, position)
        arrivals.append(tickets)
    desk.later()
    _, tickets = await poll(client, position)

    assert arrivals == [["35437"], [], [], [], [], []]
    assert tickets == ["35436"]


async def test_after_a_break_a_ticket_that_the_last_minute_kept_out_comes_next(
    zendesk, client, desk
):
    position, _ = await poll(client, None)
    desk.create(35436)
    # Nothing takes the event for two hours, so nothing polls.
    desk.clock += 2 * zendesk.client.MOST_HIDDEN_SECONDS
    desk.create(35437)
    desk.later()
    desk.change(35436)
    position, first = await poll(client, position)
    desk.later()
    _, second = await poll(client, position)

    assert (first, second) == (["35437"], ["35436"])


async def test_a_poll_forgets_a_ticket_an_hour_after_an_earlier_read_to_the_end_passed_it(
    zendesk, client, desk
):
    hour = zendesk.client.MOST_HIDDEN_SECONDS
    position, _ = await poll(client, None)
    desk.create(35436, 35437)
    desk.later()
    position, first = await poll(client, position)
    # The next read reaches the end of the export an hour after the creation of 35437.
    desk.clock = START + 1 + hour
    desk.create(35438)
    desk.later()
    position, second = await poll(client, position)
    desk.later()

    position, third = await poll(client, position)

    assert (first, second, third) == (["35436", "35437"], ["35438"], [])
    # The third read forgets 35436, created more than an hour before the end of the second
    # read, and keeps 35437, created exactly an hour before it.
    assert position["selected_tickets"] == {"35437": START + 2, "35438": START + 2 + hour}

    desk.change(35436)
    desk.change(35437, status="solved")
    desk.later()
    _, fourth = await poll(client, position)

    assert fourth == []


async def test_a_cursor_that_zendesk_lost_goes_on_from_now_after_the_tickets_that_wait(
    client, desk
):
    position, _ = await poll(client, None)
    desk.create(*range(1, 61))
    desk.later()
    position, _ = await poll(client, position)
    desk.cursors.clear()
    desk.create(61)
    desk.later()

    position, waiting_tickets = await poll(client, position)
    desk.create(62)
    desk.later()
    _, tickets = await poll(client, position)

    assert waiting_tickets == [str(number) for number in range(51, 61)]
    assert tickets == ["62"]
    assert [query for *_, query in desk.requests] == [
        {"start_time": [str(START)]},
        {"cursor": ["cursor-1"]},
        {"start_time": [str(START + 661)]},
    ]


@pytest.mark.parametrize(
    ("export", "status"),
    [(3, 401), (3, 403), (3, 429), (3, 500), (1, 422), (2, 422)],
    ids=["refused grant", "role", "rate limit", "server error", "first export", "next page"],
)
async def test_a_refusal_that_does_not_lose_the_cursor_raises_with_its_status(
    zendesk, client, desk, export, status
):
    # The first poll reads two pages, exports 1 and 2. The second poll reads its saved
    # cursor, export 3.
    desk.page_size = 1
    position, _ = await poll(client, None)
    desk.create(35436, 35437)
    desk.later()
    desk.refusals[export] = status

    with pytest.raises(zendesk.ZendeskError) as raised:
        position, _ = await poll(client, position)
        await poll(client, position)

    assert raised.value.status_code == status
    assert len(desk.requests) == export


async def test_a_poll_that_fails_leaves_its_position_for_the_retry(zendesk, client, desk):
    # The step of the watcher calls again with the same position when a call fails.
    desk.page_size = 1
    position, _ = await poll(client, None)
    desk.create(35436, 35437)
    desk.later()
    desk.refusals[2] = 500

    with pytest.raises(zendesk.ZendeskError):
        await poll(client, position)
    _, tickets = await poll(client, position)

    assert tickets == ["35436", "35437"]


async def test_a_full_position_fails_before_it_reads_the_export(zendesk, client, desk):
    position, _ = await poll(client, None)
    most = zendesk.client.MOST_SELECTED_TICKETS
    position["selected_tickets"] = {str(ticket_id): START for ticket_id in range(most)}

    with pytest.raises(zendesk.ZendeskError) as raised:
        await client.list_new_tickets(position)

    assert str(raised.value).startswith(f"The position holds {most} new tickets")
    assert not raised.value.status_code
    assert desk.requests == []
