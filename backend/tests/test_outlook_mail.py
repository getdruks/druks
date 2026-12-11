import json
from importlib import import_module
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlparse

import httpx
import pytest
from conftest import connect_service
from druks.accounts.models import Account
from druks.db import db_session
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, OauthRefreshError, ServiceConnectError
from druks.services.microsoft import MicrosoftError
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
def microsoft(monkeypatch):
    """Entra and Graph: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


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


async def test_the_card_takes_the_id_of_one_tenant(outlook_mail, druks_db):
    fields = {"client_id": "client-1", "client_secret": "secret-1"}
    with pytest.raises(ServiceConnectError, match=r"Directory \(tenant\) ID"):
        await outlook_mail.connect({"tenant_id": "common", **fields})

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


async def test_entra_refusing_a_refresh_at_the_tenant_revokes_the_sign_in(
    connection, microsoft, monkeypatch
):
    async def publish(name, **values):
        pass

    monkeypatch.setattr("druks.services.oauth.publish", publish)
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
    ("answer", "message"),
    [
        (
            httpx.Response(404, json={"error": {"code": "ErrorItemNotFound", "message": "Gone."}}),
            "HTTP 404: ErrorItemNotFound: Gone.",
        ),
        (httpx.Response(502, text="<html>Bad Gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["graph error", "html page"],
)
async def test_a_refused_request_raises_the_message_of_graph(mail, microsoft, answer, message):
    microsoft.answers = [answer]

    with pytest.raises(MicrosoftError) as raised:
        await mail.get_message("message-1")

    assert str(raised.value) == (
        f"Microsoft answered GET https://graph.microsoft.com/v1.0/me/messages/message-1 "
        f"with {message}"
    )
