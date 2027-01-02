import json
import threading
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, parse_qsl, urlparse

import httpx
import pytest
from conftest import connect_service
from druks.accounts.models import Account
from druks.db import db_session
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, OauthRefreshError, Service, ServiceConnectError
from druks.services.microsoft import MicrosoftError
from druks.settings import configure_settings
from druks.testing import asgi_client, configure_app_for_test, make_settings

TENANT = "0f3c5b2a-1111-4222-8333-444455556666"
AUTHORIZE = f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/authorize"
TOKEN = f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
GRAPH = "https://graph.microsoft.com/v1.0"
ANA = {"id": "object-ana", "mail": "ana@contoso.example", "displayName": "Ana Lima"}
BO = {"id": "object-bo", "mail": "bo@contoso.example", "displayName": "Bo Berg"}


@pytest.fixture
def outlook_mail(declared_services):
    # No app of the suite uses Outlook Mail, so only the tests that need it declare it.
    service = import_module("druks.services.outlook_mail").OutlookMail
    service_registry.register(service)
    return service


@pytest.fixture
async def card(outlook_mail, druks_db):
    return await connect_service(
        "outlook_mail",
        identity={"tenant_id": TENANT, "client_id": "client-1"},
        secrets={"client_secret": "secret-1"},
    )


@pytest.fixture
async def connection(outlook_mail, card):
    row = await VaultSecret.connect(
        db_session(),
        Audience.service("outlook_mail"),
        account_id=(await Account.get_or_create(db_session(), "op@example.com")).id,
        refresh_token="rt-graph",
        scopes=["Mail.Read", "Mail.ReadWrite", "Mail.Send", "User.Read"],
        identity={"id": ANA["id"], "email": ANA["mail"], "name": ANA["displayName"]},
    )
    return Connection(outlook_mail, row)


@pytest.fixture
async def mail(outlook_mail, connection, microsoft):
    microsoft.answers = [httpx.Response(200, json={"access_token": "at-graph"})]
    client = await outlook_mail.get_client(connection)
    microsoft.requests.clear()
    return client


async def sign_in(http: httpx.AsyncClient) -> httpx.Response:
    consent = await http.get("/api/oauth/outlook_mail/connect")
    state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
    return await http.get("/api/oauth/callback", params={"state": state, "code": "code-1"})


async def test_the_card_takes_the_id_of_one_tenant(outlook_mail, druks_db, microsoft):
    fields = {"client_id": "client-1", "client_secret": "secret-1"}
    with pytest.raises(ServiceConnectError, match=r"Directory \(tenant\) ID"):
        await outlook_mail.connect({"tenant_id": "common", **fields})

    microsoft.answers = [httpx.Response(200, json={"access_token": "at-app"})]
    card = await outlook_mail.connect({"tenant_id": TENANT.upper(), **fields})

    assert card.identity == {"tenant_id": TENANT, "client_id": "client-1"}


async def test_the_people_of_the_tenant_sign_in_at_its_endpoints(
    outlook_mail, card, microsoft, monkeypatch, tmp_path
):
    class Mailroom:
        name = "mailroom"
        mailbox = outlook_mail.with_scopes("Mail.ReadWrite", "Mail.Send")

    monkeypatch.setattr("druks.services.base.iter_apps", lambda: [Mailroom])
    microsoft.answers = [
        # Entra names Ana's permissions with the prefix of Graph, and in lower case.
        httpx.Response(
            200,
            json={
                "access_token": "at-ana",
                "refresh_token": "rt-ana",
                "scope": "https://graph.microsoft.com/Mail.ReadWrite mail.send openid",
            },
        ),
        httpx.Response(200, json=ANA),
        httpx.Response(200, json={"access_token": "at-bo", "refresh_token": "rt-bo"}),
        httpx.Response(200, json=BO),
    ]

    async with asgi_client(
        configure_app_for_test(
            settings=make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
        )
    ) as http:
        consent = await http.get("/api/oauth/outlook_mail/connect")
        for _ in range(2):
            assert (await sign_in(http)).status_code == 200

    assert consent.headers["location"].startswith(f"{AUTHORIZE}?")
    assert [str(request.url) for request in microsoft.requests[::2]] == [TOKEN, TOKEN]
    db_session().expunge_all()
    rows = {
        row.identity["id"]: row
        for row in await VaultSecret.list_connections(
            db_session(), Audience.service("outlook_mail")
        )
    }
    assert sorted(rows) == ["object-ana", "object-bo"]
    assert rows["object-ana"].scopes == ["Mail.ReadWrite", "Mail.Send", "openid"]


async def test_a_manager_signs_in_the_people_of_every_tenant(
    outlook_mail, druks_db, microsoft, tmp_path
):
    # The card of an operator refuses "common". A manager lends one client to many tenants.
    relay = "https://manager.test/services/outlook_mail"
    settings = make_settings(
        tmp_path,
        urls={"endpoint": "https://druks.example"},
        manager={
            "name": "Manager",
            "jwks_url": "https://manager.test/.well-known/jwks.json",
            "issuer": "https://manager.test",
            "audience": "druks:instance-1",
            "services": ["outlook_mail"],
            "token": "manager-secret",
        },
        services={"outlook_mail": {"url": relay, "client_id": "client-1", "tenant_id": "common"}},
    )
    configure_settings(settings)
    await Service.sync_configuration(druks_db)
    microsoft.answers = [
        httpx.Response(200, json={"access_token": "at-ana", "refresh_token": "rt-ana"}),
        httpx.Response(200, json=ANA),
    ]

    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = urlparse((await http.get("/api/oauth/outlook_mail/connect")).headers["location"])
        query = dict(parse_qsl(consent.query))
        callback = await http.get(
            "/api/oauth/callback", params={"state": query["state"], "code": "code-1"}
        )

    assert callback.status_code == 200
    assert (consent.netloc, consent.path) == (
        "login.microsoftonline.com",
        "/common/oauth2/v2.0/authorize",
    )
    assert query["redirect_uri"] == f"{relay}/oauth/callback"
    exchange = microsoft.requests[0]
    assert (str(exchange.url), exchange.headers["Authorization"]) == (
        f"{relay}/oauth/token",
        "Bearer manager-secret",
    )
    [row] = await VaultSecret.list_connections(db_session(), Audience.service("outlook_mail"))
    assert row.identity["id"] == ANA["id"]


async def test_entra_refusing_a_refresh_at_the_tenant_revokes_the_sign_in(
    connection, microsoft, monkeypatch
):
    async def publish(_session, name, **values):
        pass

    monkeypatch.setattr("druks.secrets.models.publish", publish)
    microsoft.answers = [httpx.Response(400, json={"error": "interaction_required"})]

    with pytest.raises(OauthRefreshError, match="revoked the grant"):
        await connection.get_access_token()

    assert [str(request.url) for request in microsoft.requests] == [TOKEN]
    assert not await VaultSecret.reload(db_session(), connection.id)


async def test_the_client_sends_graph_its_json_with_the_token_of_the_sign_in(mail, microsoft):
    next_link = f"{GRAPH}/me/mailFolders/inbox/messages?%24skip=1"
    page = {"value": [{"id": "message-1"}], "@odata.nextLink": next_link}
    message = {"id": "message-1", "subject": "Lunch?"}
    reply = {"comment": "Noon works."}
    draft = {"id": "draft-1", "isDraft": True}
    microsoft.answers = [
        httpx.Response(200, json=page),
        httpx.Response(200, json={"value": []}),
        httpx.Response(200, json=message),
        httpx.Response(201, json=draft),
        httpx.Response(202),
    ]

    assert await mail.list_messages("inbox", {"$top": 1}) == page
    assert await mail.get_next_page(next_link) == {"value": []}
    assert await mail.get_message("message-1") == message
    assert await mail.create_reply("message-1", reply) == draft
    assert await mail.send_draft("draft-1") == {}

    assert [(request.method, request.url) for request in microsoft.requests] == [
        ("GET", httpx.URL(f"{GRAPH}/me/mailFolders/inbox/messages", params={"$top": 1})),
        ("GET", httpx.URL(next_link)),
        ("GET", httpx.URL(f"{GRAPH}/me/messages/message-1")),
        ("POST", httpx.URL(f"{GRAPH}/me/messages/message-1/createReply")),
        ("POST", httpx.URL(f"{GRAPH}/me/messages/draft-1/send")),
    ]
    assert {request.headers["Authorization"] for request in microsoft.requests} == {
        "Bearer at-graph"
    }
    assert json.loads(microsoft.requests[3].content) == reply


@pytest.mark.parametrize(
    "next_link",
    [
        "https://graph.microsoft.com.example/v1.0/me/messages?%24skip=10",
        "http://graph.microsoft.com/v1.0/me/messages?%24skip=10",
    ],
)
async def test_a_next_link_that_leaves_graph_gets_no_request(mail, microsoft, next_link):
    with pytest.raises(MicrosoftError, match="does not lead to https://graph.microsoft.com"):
        await mail.get_next_page(next_link)

    assert not microsoft.requests


@pytest.mark.parametrize(
    ("answer", "message", "code"),
    [
        (
            httpx.Response(404, json={"error": {"code": "ErrorItemNotFound", "message": "Gone."}}),
            "HTTP 404: ErrorItemNotFound: Gone.",
            "ErrorItemNotFound",
        ),
        (
            httpx.Response(
                400,
                json={
                    "error": {
                        "code": "BadRequest",
                        "message": "No sync state.",
                        "innerError": {"code": "SyncStateNotFound"},
                    }
                },
            ),
            "HTTP 400: BadRequest: No sync state.",
            "SyncStateNotFound",
        ),
        (httpx.Response(502, text="<html>Bad Gateway</html>"), "HTTP 502: Bad Gateway", ""),
    ],
    ids=["graph error", "code in innerError", "html page"],
)
async def test_a_refused_request_raises_the_message_of_graph(
    mail, microsoft, answer, message, code
):
    microsoft.answers = [answer]

    with pytest.raises(MicrosoftError) as raised:
        await mail.get_message("message-1")

    assert str(raised.value) == (
        f"Microsoft answered GET https://graph.microsoft.com/v1.0/me/messages/message-1 "
        f"with {message}"
    )
    assert (raised.value.status_code, raised.value.code) == (answer.status_code, code)


OLD = datetime(2020, 1, 2, 8, tzinfo=UTC)


def message(message_id, received):
    """A message of Graph, which Graph received at ``received``."""
    return {
        "id": message_id,
        "receivedDateTime": f"{received:%Y-%m-%dT%H:%M:%SZ}",
        "conversationId": f"conversation-{message_id}",
        "from": {"emailAddress": {"name": "Ana Lima", "address": f"{message_id}@contoso.example"}},
        "subject": f"Subject {message_id}",
        "bodyPreview": f"Preview {message_id}",
    }


class Mailbox:
    """The folders of a mailbox at Graph, and the clock of Graph, which the client reads too.
    The delta of a folder lists its changes in their order, and a link names the index of
    the next change. Each request moves the clock on by ``seconds_per_request``. Each item
    of ``refusals`` answers one request in turn: a status and an error code refuse it, and
    None lets Graph answer it."""

    def __init__(self):
        self.now = datetime(2027, 3, 29, 8, tzinfo=UTC)
        self.seconds_per_request = 0
        self.changes = defaultdict(list)
        self.page_size = 10
        self.refusals = []

    def record(self, *changes, folder="Inbox"):
        self.changes[folder].extend(changes)

    def deliver(self, *message_ids, folder="Inbox"):
        """Put a message in ``folder`` for each of ``message_ids``, received now."""
        messages = [message(message_id, self.now) for message_id in message_ids]
        self.record(*messages, folder=folder)
        return messages

    def answer(self, link, query):
        self.now += timedelta(seconds=self.seconds_per_request)
        refused = self.refusals.pop(0) if self.refusals else None
        if refused:
            status, code = refused
            return status, {"error": {"code": code, "message": "Refused."}}
        [token] = query.get("$skiptoken") or query.get("$deltatoken") or ["0"]
        start = int(token)
        changes = self.changes[link.split("/")[-3]]
        end = start + self.page_size
        if end < len(changes):
            return 200, {"value": changes[start:end], "@odata.nextLink": f"{link}?$skiptoken={end}"}
        delta_link = f"{link}?$deltatoken={len(changes)}"
        return 200, {"value": changes[start:], "@odata.deltaLink": delta_link}


class GraphApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        self.server.requests.append(query)
        link = f"http://127.0.0.1:{self.server.server_port}{url.path}"
        status, answer = self.server.mailbox.answer(link, query)
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def mailbox():
    return Mailbox()


@pytest.fixture
def graph_api(mailbox):
    server = ThreadingHTTPServer(("127.0.0.1", 0), GraphApi)
    server.mailbox = mailbox
    server.requests = []
    # shutdown() waits up to one poll interval.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
async def outlook(outlook_mail, mailbox, graph_api, monkeypatch):
    """The mail calls of a sign-in, at the fake Graph and on its clock."""
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    clock = Mock(wraps=datetime)
    clock.now.side_effect = lambda timezone: mailbox.now.astimezone(timezone)
    monkeypatch.setattr("druks.services.outlook_mail.client.datetime", clock)
    monkeypatch.setattr(
        "druks.services.outlook_mail.client.time",
        SimpleNamespace(monotonic=lambda: mailbox.now.timestamp()),
    )
    client = await outlook_mail.get_client(
        Connection(outlook_mail, SimpleNamespace(id="sign-in-1"))
    )
    client.url = f"http://127.0.0.1:{graph_api.server_port}"
    return client


async def list_message_ids(outlook, position, **values):
    position, mails = await outlook.list_new_messages(position, **values)
    return position, [mail["message_id"] for mail in mails]


async def test_the_first_poll_gives_the_position_of_now_and_no_old_mail(
    mailbox, graph_api, outlook
):
    mailbox.page_size = 1
    mailbox.record(message("old-1", OLD), message("old-2", OLD))
    # Graph received this mail in the second of the first poll, before the poll.
    [a] = mailbox.deliver("a")

    position, mails = await outlook.list_new_messages(None)
    # A later round lists the read flag of the mail as the mail.
    mailbox.record(a)
    mailbox.deliver("new")
    _, new = await list_message_ids(outlook, position)

    assert (mails, new) == ([], ["new"])
    assert graph_api.requests[0]["$filter"] == ["receivedDateTime ge 2027-03-29T08:00:00Z"]


async def test_each_poll_reads_every_page_of_the_mails_after_its_position(mailbox, outlook):
    mailbox.page_size = 2
    position, _ = await outlook.list_new_messages(None)
    mailbox.deliver("a", "b", "c")
    position, first = await list_message_ids(outlook, position)
    mailbox.deliver("d")
    position, second = await list_message_ids(outlook, position)
    _, third = await list_message_ids(outlook, position)

    assert (first, second, third) == (["a", "b", "c"], ["d"], [])


async def test_a_burst_over_the_limit_comes_in_whole_pages_over_two_polls(mailbox, outlook):
    mailbox.page_size = 7
    position, _ = await outlook.list_new_messages(None)
    burst = [f"mail-{number}" for number in range(60)]
    delivered = mailbox.deliver(*burst)
    # Graph can list a mail twice in a round.
    mailbox.record(delivered[3])

    position, first = await list_message_ids(outlook, position)
    _, second = await list_message_ids(outlook, position)
    # When a call fails, the watcher calls again with the same position.
    _, again = await list_message_ids(outlook, position)

    assert (first, second, again) == (burst[:56], burst[56:], burst[56:])


async def test_a_poll_reads_pages_for_40_seconds_and_the_next_poll_goes_on(mailbox, outlook):
    mailbox.page_size = 1
    position, _ = await outlook.list_new_messages(None)
    mailbox.deliver("a", "b", "c")
    # A request takes 20 seconds, so a poll reads two pages in its 40 seconds.
    mailbox.seconds_per_request = 20

    position, first = await list_message_ids(outlook, position)
    _, second = await list_message_ids(outlook, position)

    assert (first, second) == (["a", "b"], ["c"])


async def test_read_flags_deletions_and_mail_again_give_no_mail(mailbox, outlook):
    mailbox.record(message("old", OLD))
    position, _ = await outlook.list_new_messages(None)
    a, _ = mailbox.deliver("a", "b")
    position, first = await list_message_ids(outlook, position)
    # Despite changeType, Graph lists the read flag of a mail as the whole mail, also of
    # older mail, a read flag as the changed property alone, and a deletion.
    mailbox.record(
        a,
        message("old", OLD),
        {"id": "b", "isRead": True},
        {"id": "b", "@removed": {"reason": "deleted"}},
    )
    mailbox.deliver("c")
    _, second = await list_message_ids(outlook, position)

    assert (first, second) == (["a", "b"], ["c"])


async def test_a_mail_gives_nothing_again_after_the_position_forgets_it(mailbox, outlook):
    position, _ = await outlook.list_new_messages(None)
    [a] = mailbox.deliver("a")
    position, first = await list_message_ids(outlook, position)
    # Each poll ends a round of the delta, ten minutes after the poll before it.
    for _ in range(2):
        mailbox.now += timedelta(minutes=10)
        position, _ = await list_message_ids(outlook, position)
    mailbox.record(a)
    position, later = await list_message_ids(outlook, position)

    assert (first, later) == (["a"], [])
    assert position["arrivals"] == {}


@pytest.mark.parametrize(
    ("status", "code"),
    [(410, "resyncRequired"), (404, "syncStateNotFound"), (400, "SyncStateNotFound")],
    ids=["gone", "code of the docs", "code of Exchange"],
)
async def test_a_position_that_graph_no_longer_has_goes_on_from_now(
    mailbox, graph_api, outlook, status, code
):
    mailbox.page_size = 1
    position, _ = await outlook.list_new_messages(None)
    mailbox.deliver("a", "missed")
    mailbox.now += timedelta(hours=1)
    # Graph answers the first page of the round, and then no longer has the link of the next.
    mailbox.refusals = [None, (status, code)]

    position, first = await list_message_ids(outlook, position)
    mailbox.deliver("new")
    _, second = await list_message_ids(outlook, position)

    assert (first, second) == (["a"], ["new"])
    assert [query["$filter"] for query in graph_api.requests if "$filter" in query] == [
        ["receivedDateTime ge 2027-03-29T08:00:00Z"],
        ["receivedDateTime ge 2027-03-29T09:00:00Z"],
    ]


async def test_folder_names_the_folder_that_the_polls_read(mailbox, outlook):
    position, _ = await outlook.list_new_messages(None, folder="Archive")
    mailbox.deliver("inbox")
    mailbox.deliver("archived", folder="Archive")

    _, mails = await list_message_ids(outlook, position, folder="Archive")

    assert mails == ["archived"]


async def test_a_mail_holds_only_the_address_of_its_sender_in_lower_case(mailbox, outlook):
    position, _ = await outlook.list_new_messages(None)
    a, b, c = (message(message_id, mailbox.now) for message_id in "abc")
    mailbox.record(
        {
            **a,
            "from": {"emailAddress": {"name": "Ana Lima", "address": "Ana.Lima@Contoso.Example"}},
        },
        # Exchange can name a sender by its directory path in place of an address.
        {**b, "from": {"emailAddress": {"name": "Bo", "address": "/O=CONTOSO/CN=BO"}}},
        {**c, "from": None},
    )

    _, mails = await outlook.list_new_messages(position)

    assert mails == [
        {
            "message_id": "a",
            "conversation_id": "conversation-a",
            "sender": "ana.lima@contoso.example",
            "subject": "Subject a",
            "snippet": "Preview a",
        },
        {
            "message_id": "b",
            "conversation_id": "conversation-b",
            "sender": None,
            "subject": "Subject b",
            "snippet": "Preview b",
        },
        {
            "message_id": "c",
            "conversation_id": "conversation-c",
            "sender": None,
            "subject": "Subject c",
            "snippet": "Preview c",
        },
    ]
