import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl, urlparse

import httpx
import pytest
from conftest import connect_service
from druks.db import db_session
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, OauthExchangeError
from druks.testing import asgi_client, configure_app_for_test, make_settings
from pydantic import ValidationError

ACCOUNT_ID = "f1b2c3d4-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
OTHER_ACCOUNT_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
API = f"https://na3.docusign.net/restapi/v2.1/accounts/{ACCOUNT_ID}"
ENVELOPE_ID = "93be49ab-1a2b-4c3d-9e8f-7a6b5c4d3e2f"
ENVELOPE_URL = f"{API}/envelopes/{ENVELOPE_ID}"
USERINFO = "https://account.docusign.com/oauth/userinfo"
TOKEN = "secret-docusign-access-token"
TOKENS = {
    "access_token": TOKEN,
    "token_type": "Bearer",
    "refresh_token": "refresh-token-1",
    "expires_in": 28800,
    "scope": "signature extended",
}
CARD = {
    "account_id": ACCOUNT_ID,
    "server": "na3",
    "account_server": "account.docusign.com",
    "client_id": "druks",
}
SECRETS = {"client_secret": "docusign-secret"}
SETTINGS = {"account_id": ACCOUNT_ID, "client_id": "druks", "client_secret": "secret"}
NONE_FOUND = httpx.Response(200, json={"resultSetSize": "0", "totalSetSize": "0"})
USER = {
    "sub": "4799e5e9-1559-4915-9862-cf4713bbcacc",
    "name": "Ana Lima",
    "email": "ana@acme.example",
    "accounts": [
        {
            "account_id": OTHER_ACCOUNT_ID,
            "is_default": True,
            "account_name": "Acme Sales",
            "base_uri": "https://na2.docusign.net",
        },
        {
            "account_id": ACCOUNT_ID,
            "is_default": False,
            "account_name": "Acme Legal",
            "base_uri": "https://na3.docusign.net",
        },
    ],
}
SIGN_HERE = {"documentId": "1", "pageNumber": "1", "xPosition": "100", "yPosition": "150"}
ENVELOPE = {
    "emailSubject": "Please sign the lease",
    "documents": [{"documentId": "1", "name": "Lease.pdf", "documentBase64": "JVBERi0xLjcK"}],
    "recipients": {
        "signers": [
            {
                "recipientId": "1",
                "name": "Bea Costa",
                "email": "bea@example.com",
                "tabs": {"signHereTabs": [SIGN_HERE]},
            },
        ],
    },
}
MISSING_DOCUMENT = (
    "The DocumentId specified in the tab element does not refer to a document in this "
    "envelope. Tab refers to DocumentId 2 which is not present."
)
APP_FILE = """
apiVersion: druks/v1
kind: App
name: contracts
records:
  - name: Signer
    fields:
      - {name: account, type: docusign, key: true}
workflows:
  - name: read_account
    record: Signer
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s -H "Authorization: Bearer $DOCUSIGN" \\
            https://na3.docusign.net/restapi/v2.1/accounts/f1b2c3d4-5e6f-4a7b-8c9d-0e1f2a3b4c5d
        access: [docusign.signature]
"""


@pytest.fixture
def docusign(declared_services):
    # No app of the suite uses Docusign, so only the tests that need it declare it.
    module = import_module("druks.services.docusign")
    service_registry.register(module.Docusign)
    return module


@pytest.fixture
def docusign_api(monkeypatch):
    """Docusign: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def card(docusign, druks_db):
    return await connect_service("docusign", identity=CARD, secrets=SECRETS)


@pytest.fixture
async def client(docusign, card, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=TOKEN))
    connection = Connection(docusign.Docusign, SimpleNamespace(id="sign-in-1"))
    return await docusign.Docusign.get_client(connection)


async def sign_in(tmp_path) -> httpx.Response:
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = await http.get("/api/oauth/docusign/connect")
        state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
        return await http.get("/api/oauth/callback", params={"state": state, "code": "code-1"})


@pytest.mark.parametrize(
    "server",
    ["https://na3.docusign.net", "na3.docusign.net", "na3.example#", "na3:443"],
    ids=["address", "host", "other host", "port"],
)
def test_the_card_takes_only_the_server_of_an_account(docusign, server):
    with pytest.raises(ValidationError, match="The server must be only the first part"):
        docusign.Docusign.settings_model(**SETTINGS, server=server)


@pytest.mark.parametrize(
    "values",
    [
        {"server": "demo"},
        {"server": "demo", "account_server": "account.docusign.com"},
        {"server": "na3", "account_server": "account-d.docusign.com"},
        {"server": "na3", "account_server": "account.example"},
    ],
    ids=["demo with the default", "demo in production", "na3 in development", "other host"],
)
def test_the_card_takes_the_account_server_of_the_environment_of_its_server(docusign, values):
    with pytest.raises(ValidationError, match="The account server is account-d.docusign.com"):
        docusign.Docusign.settings_model(**SETTINGS, **values)


async def test_a_sign_in_is_the_user_of_the_account_of_the_card(card, docusign_api, tmp_path):
    docusign_api.answers = [httpx.Response(200, json=TOKENS), httpx.Response(200, json=USER)]

    assert (await sign_in(tmp_path)).status_code == 200

    token, userinfo = docusign_api.requests
    assert (token.method, str(token.url)) == ("POST", "https://account.docusign.com/oauth/token")
    assert token.headers["Authorization"].startswith("Basic ")
    assert (userinfo.method, str(userinfo.url)) == ("GET", USERINFO)
    assert userinfo.headers["Authorization"] == f"Bearer {TOKEN}"
    [row] = await VaultSecret.list_connections(db_session(), Audience.service("docusign"))
    assert row.identity == {
        "sub": USER["sub"],
        "email": "ana@acme.example",
        "name": "Ana Lima",
        "account_name": "Acme Legal",
    }


async def test_a_sign_in_of_the_developer_environment_goes_to_its_account_server(
    docusign, docusign_api, druks_db, tmp_path
):
    demo = {**CARD, "server": "demo", "account_server": "account-d.docusign.com"}
    await connect_service("docusign", identity=demo, secrets=SECRETS)
    account = {**USER["accounts"][1], "base_uri": "https://demo.docusign.net"}
    docusign_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(200, json={**USER, "accounts": [account]}),
    ]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [str(request.url) for request in docusign_api.requests] == [
        "https://account-d.docusign.com/oauth/token",
        "https://account-d.docusign.com/oauth/userinfo",
    ]


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        (
            {"account_id": "7c6d5e4f-3a2b-4c1d-8e9f-0a1b2c3d4e5f"},
            "ana@acme.example is not a user of the Docusign account "
            "7c6d5e4f-3a2b-4c1d-8e9f-0a1b2c3d4e5f. Sign in as a user of that account, or paste "
            "the API Account ID of the Apps and Keys page on the card",
        ),
        (
            {"server": "na2"},
            f"The Docusign account {ACCOUNT_ID} is at https://na3.docusign.net, not at "
            "https://na2.docusign.net. Paste the server of its Account Base URI on the card",
        ),
    ],
    ids=["other account", "other server"],
)
async def test_a_sign_in_fails_when_the_card_names_no_account_of_the_user(
    docusign, docusign_api, druks_db, values, reason
):
    await connect_service("docusign", identity={**CARD, **values}, secrets=SECRETS)
    docusign_api.answers = [httpx.Response(200, json=USER)]

    with pytest.raises(OauthExchangeError) as raised:
        await docusign.Docusign.Authentication.get_identity(TOKEN)

    assert str(raised.value) == f"OAuth exchange for 'docusign' failed: {reason}. Connect it again."


async def test_docusign_refusing_the_userinfo_stores_no_sign_in(card, docusign_api, tmp_path):
    docusign_api.answers = [httpx.Response(200, json=TOKENS), httpx.Response(401)]

    page = await sign_in(tmp_path)

    assert page.status_code == 400
    assert f"Docusign answered GET {USERINFO} with HTTP 401: Unauthorized" in page.text
    assert not await VaultSecret.list_connections(db_session(), Audience.service("docusign"))


async def test_a_sign_in_fails_when_docusign_gives_no_answer(docusign, card, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(OauthExchangeError) as raised:
        await docusign.Docusign.Authentication.get_identity(TOKEN)

    assert str(raised.value) == (
        "OAuth exchange for 'docusign' failed: Druks could not reach Docusign. Connect it again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_docusign_its_json_with_the_access_token(client, docusign_api):
    created = {"envelopeId": ENVELOPE_ID, "status": "created", "uri": f"/envelopes/{ENVELOPE_ID}"}
    sent = {"envelopeId": ENVELOPE_ID}
    envelope = {"envelopeId": ENVELOPE_ID, "status": "completed"}
    pdf = b"%PDF-1.7 signed lease"
    docusign_api.answers = [
        NONE_FOUND,
        httpx.Response(201, json=created),
        httpx.Response(200, json={"envelopeId": ENVELOPE_ID, "status": "created"}),
        httpx.Response(200, json=sent),
        httpx.Response(200, json=envelope),
        httpx.Response(200, content=pdf, headers={"Content-Type": "application/pdf"}),
    ]

    assert await client.create_envelope(ENVELOPE, transaction_id="lease-42") == created
    assert await client.send_envelope(ENVELOPE_ID) == sent
    assert await client.get_envelope(ENVELOPE_ID) == envelope
    assert await client.read_document(ENVELOPE_ID) == pdf

    assert [(request.method, str(request.url)) for request in docusign_api.requests] == [
        ("GET", f"{API}/envelopes?transaction_ids=lease-42"),
        ("POST", f"{API}/envelopes"),
        ("GET", ENVELOPE_URL),
        ("PUT", ENVELOPE_URL),
        ("GET", ENVELOPE_URL),
        ("GET", f"{ENVELOPE_URL}/documents/combined"),
    ]
    assert {request.headers["Authorization"] for request in docusign_api.requests} == {
        f"Bearer {TOKEN}"
    }
    _, create, _, send, _, _ = docusign_api.requests
    assert [json.loads(request.content) for request in (create, send)] == [
        {**ENVELOPE, "status": "created", "transactionId": "lease-42"},
        {"status": "sent"},
    ]


async def test_a_create_that_runs_again_returns_the_draft_of_its_transaction_id(
    client, docusign_api
):
    draft = {"envelopeId": ENVELOPE_ID, "status": "created", "transactionId": "lease-42"}
    docusign_api.answers = [httpx.Response(200, json={"resultSetSize": "1", "envelopes": [draft]})]

    assert await client.create_envelope(ENVELOPE, transaction_id="lease-42") == draft

    assert [request.method for request in docusign_api.requests] == ["GET"]


async def test_a_send_that_runs_again_does_not_send_the_envelope_again(client, docusign_api):
    envelope = {"envelopeId": ENVELOPE_ID, "status": "sent"}
    docusign_api.answers = [httpx.Response(200, json=envelope)]

    assert await client.send_envelope(ENVELOPE_ID) == envelope

    assert [(request.method, str(request.url)) for request in docusign_api.requests] == [
        ("GET", ENVELOPE_URL)
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                400,
                json={"errorCode": "TAB_REFERS_TO_MISSING_DOCUMENT", "message": MISSING_DOCUMENT},
            ),
            f"HTTP 400: TAB_REFERS_TO_MISSING_DOCUMENT: {MISSING_DOCUMENT}",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["invalid tab", "answer with no json"],
)
async def test_a_refused_call_raises_the_error_of_docusign(
    docusign, client, docusign_api, answer, reason
):
    docusign_api.answers = [NONE_FOUND, answer]

    with pytest.raises(docusign.DocusignError) as raised:
        await client.create_envelope(ENVELOPE, transaction_id="lease-42")

    assert str(raised.value) == f"Docusign answered POST {API}/envelopes with {reason}"


def test_a_step_of_an_app_file_takes_the_sign_in_of_docusign(docusign, tmp_path):
    app_file = tmp_path / "contracts.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
