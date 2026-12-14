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

API = "https://api.xero.com/api.xro/2.0"
CONNECTIONS = "https://api.xero.com/connections"
USERINFO = "https://identity.xero.com/connect/userinfo"
TOKEN = "secret-xero-access-token"
TOKENS = {
    "access_token": TOKEN,
    "refresh_token": "refresh-token-1",
    "expires_in": 1800,
    "token_type": "Bearer",
    "scope": "openid profile email accounting.contacts.read offline_access",
}
USER = {
    "sub": "a3a4dbaf-3495-4e05-9f6c-3e6bb7a4f9ab",
    "xero_userid": "1945393b-6eb7-4143-b083-7ab26cd7690b",
    "email": "ana@example.com",
    "given_name": "Ana",
    "family_name": "Lima",
}
TENANT_ID = "fe79f7dd-b6d4-4a92-ba7b-538af6289c58"
ACME = {
    "id": "7cb59f93-2964-421d-bb5e-a0f7a4572a44",
    "tenantId": TENANT_ID,
    "tenantType": "ORGANISATION",
    "tenantName": "Acme Ltd",
}
DEMO = {
    "id": "e1eede29-f875-4a5d-8470-17f6a29a88b1",
    "tenantId": "b1f8c9e2-6d3a-4c1e-9f0a-2d7e5b4c3a10",
    "tenantType": "ORGANISATION",
    "tenantName": "Demo Company (Global)",
}
CONTACT_ID = "bd2270c3-8706-4c11-9cfb-000b551c3f51"
CONTACT = {"ContactID": CONTACT_ID, "Name": "Bea Costa Ltd", "ContactStatus": "ACTIVE"}
LINE_ITEM = {
    "Description": "Workshop, December 12",
    "Quantity": 1,
    "UnitAmount": 900.0,
    "AccountCode": "200",
    "TaxType": "OUTPUT2",
}
INVOICE = {"Contact": {"ContactID": CONTACT_ID}, "CurrencyCode": "EUR", "LineItems": [LINE_ITEM]}
DRAFT = {
    **INVOICE,
    "InvoiceID": "243216c5-369e-4056-ac67-05388f86dc81",
    "Type": "ACCREC",
    "Status": "DRAFT",
}
ACCOUNT = "Account code '999' is not a valid code for this document."
TAX = "The TaxType code 'OUTPUT9' does not exist."
INVALID = {
    "ErrorNumber": 10,
    "Type": "ValidationException",
    "Message": "A validation exception occurred",
    "Elements": [{**DRAFT, "ValidationErrors": [{"Message": ACCOUNT}, {"Message": TAX}]}],
}
UNREAD = {
    "ErrorNumber": 14,
    "Type": "PostDataInvalidException",
    "Message": "JSON for post data was invalid",
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: invoicing
records:
  - name: Bookkeeper
    fields:
      - {name: account, type: xero, key: true}
workflows:
  - name: list_drafts
    record: Bookkeeper
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          tenant=$(curl -s -H "Authorization: Bearer $XERO" https://api.xero.com/connections \\
            | jq -r '.[] | select(.tenantName == "Acme Ltd") | .tenantId')
          curl -s "https://api.xero.com/api.xro/2.0/Invoices?Statuses=DRAFT" \\
            -H "Authorization: Bearer $XERO" -H "xero-tenant-id: $tenant" \\
            -H "Accept: application/json"
        access: [xero.read]
"""


def page(key: str, *records, number: int = 1, page_count: int = 1) -> httpx.Response:
    """Page ``number`` of the ``page_count`` pages of a list of Xero."""
    pagination = {"page": number, "pageSize": 1000, "pageCount": page_count}
    return httpx.Response(200, json={"pagination": pagination, key: list(records)})


def answer(key: str, record: dict) -> httpx.Response:
    """Xero's answer to a write of one record."""
    return httpx.Response(200, json={"Id": "c2a1b3d4-0e5f-4a6b-8c7d-9e0f1a2b3c4d", key: [record]})


def without(record: dict, key: str) -> dict:
    """``record`` without its ``key``."""
    return {name: value for name, value in record.items() if name != key}


@pytest.fixture
def xero(declared_services):
    # No app of the suite uses Xero, so only the tests that need it declare it.
    module = import_module("druks.services.xero")
    service_registry.register(module.Xero)
    return module


@pytest.fixture
def xero_api(monkeypatch):
    """Xero: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def card(xero, druks_db):
    return await connect_service(
        "xero",
        identity={"client_id": "druks", "organisation": "Acme Ltd"},
        secrets={"client_secret": "xero-secret"},
    )


@pytest.fixture
async def client(xero, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=TOKEN))
    row = SimpleNamespace(id="sign-in-1", identity={"tenant_id": TENANT_ID})
    return await xero.Xero.get_client(Connection(xero.Xero, row))


async def sign_in(tmp_path) -> httpx.Response:
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = await http.get("/api/oauth/xero/connect")
        state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
        return await http.get("/api/oauth/callback", params={"state": state, "code": "code-1"})


async def test_a_sign_in_keeps_the_organisation_that_the_card_names(card, xero_api, tmp_path):
    xero_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(200, json=USER),
        httpx.Response(200, json=[DEMO, ACME]),
    ]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [(request.method, str(request.url)) for request in xero_api.requests] == [
        ("POST", "https://identity.xero.com/connect/token"),
        ("GET", USERINFO),
        ("GET", CONNECTIONS),
    ]
    assert xero_api.requests[2].headers["Authorization"] == f"Bearer {TOKEN}"
    [row] = await VaultSecret.list_connections(db_session(), Audience.service("xero"))
    assert row.identity == {"sub": USER["sub"], "email": USER["email"], "tenant_id": TENANT_ID}


@pytest.mark.parametrize(
    ("tenants", "names"),
    [
        ([DEMO], "Demo Company (Global)"),
        ([ACME, {**ACME, "tenantId": DEMO["tenantId"]}], "Acme Ltd, Acme Ltd"),
    ],
    ids=["no organisation of that name", "two organisations of that name"],
)
async def test_a_sign_in_fails_unless_one_organisation_has_the_name_of_the_card(
    xero, card, xero_api, tenants, names
):
    xero_api.answers = [httpx.Response(200, json=USER), httpx.Response(200, json=tenants)]

    with pytest.raises(OauthExchangeError) as raised:
        await xero.Xero.Authentication.get_identity(TOKEN)

    assert str(raised.value) == (
        "OAuth exchange for 'xero' failed: The sign-in must reach one organisation named "
        f"'Acme Ltd'. It reaches: {names}. Allow 'Acme Ltd' at Xero, or put one of these names "
        "on the card. Connect it again."
    )


async def test_xero_refusing_the_connections_stores_no_sign_in(card, xero_api, tmp_path):
    xero_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(200, json=USER),
        httpx.Response(401),
    ]

    page = await sign_in(tmp_path)

    assert page.status_code == 400
    assert f"Xero answered GET {CONNECTIONS} with HTTP 401: Unauthorized" in page.text
    assert not await VaultSecret.list_connections(db_session(), Audience.service("xero"))


async def test_a_sign_in_fails_when_the_userinfo_of_xero_names_no_user(xero, card, xero_api):
    xero_api.answers = [httpx.Response(401)]

    with pytest.raises(OauthExchangeError) as raised:
        await xero.Xero.Authentication.get_identity(TOKEN)

    assert str(raised.value) == (
        "OAuth exchange for 'xero' failed: Druks read no user from the userinfo of Xero. "
        "Connect it again."
    )


async def test_a_sign_in_fails_when_xero_gives_no_answer(xero, card, monkeypatch, caplog):
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url == USERINFO:
            return httpx.Response(200, json=USER)
        # h11 quotes a header value that it refuses, such as a token with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    async def answer(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)

    with pytest.raises(OauthExchangeError) as raised:
        await xero.Xero.Authentication.get_identity(TOKEN)

    assert str(raised.value) == (
        "OAuth exchange for 'xero' failed: Druks could not reach Xero. Connect it again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_xero_its_json_in_the_organisation_of_the_card(client, xero_api):
    new_contact = without(CONTACT, "ContactID")
    renamed = {"Name": "Bea Costa GmbH"}
    changed = {**CONTACT, **renamed}
    xero_api.answers = [
        httpx.Response(200, json=[DEMO, ACME]),
        page("Contacts", CONTACT),
        page("Invoices", DRAFT),
        answer("Contacts", CONTACT),
        answer("Contacts", changed),
        answer("Invoices", DRAFT),
    ]

    assert await client.list_tenants() == [DEMO, ACME]
    assert await client.list_contacts(searchTerm="Costa") == [CONTACT]
    assert await client.list_invoices(Statuses="DRAFT") == [DRAFT]
    assert await client.create_contact(new_contact, idempotency_key="c-1042") == CONTACT
    assert await client.update_contact(CONTACT_ID, renamed, idempotency_key="r-1042") == changed
    assert await client.create_draft_invoice(INVOICE, idempotency_key="order-1042") == DRAFT

    first_page = {"pageSize": 1000, "page": 1}
    assert [(request.method, request.url) for request in xero_api.requests] == [
        ("GET", httpx.URL(CONNECTIONS)),
        ("GET", httpx.URL(f"{API}/Contacts", params={"searchTerm": "Costa", **first_page})),
        ("GET", httpx.URL(f"{API}/Invoices", params={"Statuses": "DRAFT", **first_page})),
        ("PUT", httpx.URL(f"{API}/Contacts")),
        ("POST", httpx.URL(f"{API}/Contacts/{CONTACT_ID}")),
        ("PUT", httpx.URL(f"{API}/Invoices")),
    ]
    assert {request.headers["Authorization"] for request in xero_api.requests} == {
        f"Bearer {TOKEN}"
    }
    assert {request.headers["xero-tenant-id"] for request in xero_api.requests} == {TENANT_ID}
    *_, create, update, draft = xero_api.requests
    assert [request.headers["Idempotency-Key"] for request in (create, update, draft)] == [
        "c-1042",
        "r-1042",
        "order-1042",
    ]
    assert [json.loads(request.content) for request in (create, update, draft)] == [
        {"Contacts": [new_contact]},
        {"Contacts": [renamed]},
        {"Invoices": [{**INVOICE, "Type": "ACCREC", "Status": "DRAFT"}]},
    ]


async def test_a_list_asks_for_each_page_by_its_number(client, xero_api):
    older = {**DRAFT, "InvoiceID": "0032ab28-9b5c-4d1e-8f3a-6c7d8e9f0a1b"}
    xero_api.answers = [
        page("Invoices", DRAFT, number=1, page_count=2),
        page("Invoices", older, number=2, page_count=2),
    ]

    assert await client.list_invoices(ContactIDs=CONTACT_ID) == [DRAFT, older]

    search = {"ContactIDs": CONTACT_ID, "pageSize": 1000}
    assert [request.url for request in xero_api.requests] == [
        httpx.URL(f"{API}/Invoices", params={**search, "page": 1}),
        httpx.URL(f"{API}/Invoices", params={**search, "page": 2}),
    ]


@pytest.mark.parametrize(
    "invoice",
    [{**INVOICE, "Status": "AUTHORISED"}, {**INVOICE, "Type": "ACCPAY"}],
    ids=["approved", "bill"],
)
async def test_the_client_creates_only_a_draft_sales_invoice(client, xero_api, invoice):
    with pytest.raises(ValueError, match="The client creates only a draft sales invoice"):
        await client.create_draft_invoice(invoice, idempotency_key="order-1042")

    assert not xero_api.requests


@pytest.mark.parametrize(
    "invoice",
    [
        {**INVOICE, "Contact": {"Name": "Bea Costa Ltd"}},
        without(INVOICE, "CurrencyCode"),
        {**INVOICE, "LineItems": []},
        {**INVOICE, "LineItems": [without(LINE_ITEM, "AccountCode")]},
        {**INVOICE, "LineItems": [LINE_ITEM, without(LINE_ITEM, "TaxType")]},
    ],
    ids=["contact by name", "no currency", "no line item", "no account code", "no tax type"],
)
async def test_an_invoice_that_does_not_name_what_it_bills_is_not_sent(client, xero_api, invoice):
    with pytest.raises(ValueError, match="An invoice must name each value that it bills"):
        await client.create_draft_invoice(invoice, idempotency_key="order-1042")

    assert not xero_api.requests


@pytest.mark.parametrize(
    ("refusal", "reason"),
    [
        (
            httpx.Response(400, json=INVALID),
            f"HTTP 400: A validation exception occurred; {ACCOUNT}; {TAX}",
        ),
        (httpx.Response(400, json=UNREAD), "HTTP 400: JSON for post data was invalid"),
        (
            httpx.Response(429, headers={"Retry-After": "12"}, text="Rate limit exceeded"),
            "HTTP 429: Too Many Requests",
        ),
    ],
    ids=["invalid invoice", "unread body", "rate limit"],
)
async def test_a_refused_call_raises_the_error_of_xero(xero, client, xero_api, refusal, reason):
    xero_api.answers = [refusal]

    with pytest.raises(xero.XeroError) as raised:
        await client.create_draft_invoice(INVOICE, idempotency_key="order-1042")

    assert str(raised.value) == f"Xero answered PUT {API}/Invoices with {reason}"


def test_a_step_of_an_app_file_takes_the_sign_in_of_xero(xero, tmp_path):
    app_file = tmp_path / "invoicing.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
