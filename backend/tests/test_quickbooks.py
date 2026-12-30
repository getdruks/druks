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
from druks.services.base import SignInAuth
from druks.testing import asgi_client, configure_app_for_test, make_settings
from pydantic import ValidationError

REALM = "1231434565226279"
API = f"https://quickbooks.api.intuit.com/v3/company/{REALM}"
ESTIMATE_URL = f"{API}/estimate"
TOKEN = "secret-quickbooks-access-token"
TOKENS = {
    "access_token": TOKEN,
    "refresh_token": "refresh-token-1",
    "token_type": "bearer",
    "expires_in": 3600,
    "x_refresh_token_expires_in": 8726400,
}
USERINFO = "https://accounts.platform.intuit.com/v1/openid_connect/userinfo"
USER = {
    "sub": "8c1f4b1e-6a0f-4c8e-9d3b-2f5a7e9b1c3d",
    "email": "ana@acme.example",
    "emailVerified": True,
    "givenName": "Ana",
    "familyName": "Lima",
}
CARD = {"realm_id": REALM, "api_host": "quickbooks.api.intuit.com", "client_id": "druks"}
SECRETS = {"client_secret": "quickbooks-secret"}
COMPANY = {"Id": "1", "CompanyName": "Acme Plumbing", "Country": "US"}
TIME = "2026-12-14T09:30:00.000-08:00"
CUSTOMER = {"Id": "58", "DisplayName": "Bea Costa", "Active": True, "SyncToken": "0"}
ITEM = {"Id": "11", "Name": "Pump", "Type": "Inventory", "UnitPrice": 15, "SyncToken": "2"}
LINE = {
    "DetailType": "SalesItemLineDetail",
    "Amount": 30.0,
    "SalesItemLineDetail": {"ItemRef": {"value": "11"}, "Qty": 2, "TaxCodeRef": {"value": "NON"}},
}
ESTIMATE = {"CustomerRef": {"value": "58"}, "CurrencyRef": {"value": "USD"}, "Line": [LINE]}
CREATED = {**ESTIMATE, "Id": "177", "SyncToken": "0", "TotalAmt": 30.0}
EXPIRY = {"ExpirationDate": "2027-01-31"}
STALE = (
    "Stale Object Error : You and Ana Lima were working on this at the same time. Ana Lima "
    "finished before you did, so your work was not saved."
)
INVALID = "A business validation error has occurred while processing your request"
AMOUNT = "Business Validation Error: You must set a transaction amount."
REFUSED = "message=AuthenticationFailed; errorCode=003200; statusCode=401"
APP_FILE = """
apiVersion: druks/v1
kind: App
name: bookkeeping
records:
  - name: Bookkeeper
    fields:
      - {name: account, type: quickbooks, key: true}
workflows:
  - name: read_company
    record: Bookkeeper
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          company=1231434565226279
          curl -s "https://quickbooks.api.intuit.com/v3/company/$company/companyinfo/$company" \\
            -H "Authorization: Bearer $QUICKBOOKS" -H "Accept: application/json"
        access: [quickbooks.accounting]
"""


def fault(message: str, code: str, detail: str) -> dict:
    """An answer of Intuit with a fault of one error."""
    error = {"Message": message, "Detail": detail, "code": code, "element": ""}
    return {"Fault": {"Error": [error], "type": "ValidationFault"}, "time": TIME}


@pytest.fixture
def quickbooks(declared_services):
    # No app of the suite uses QuickBooks, so only the tests that need it declare it.
    module = import_module("druks.services.quickbooks")
    service_registry.register(module.Quickbooks)
    return module


@pytest.fixture
def quickbooks_api(monkeypatch):
    """Intuit: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def card(quickbooks, druks_db):
    return await connect_service("quickbooks", identity=CARD, secrets=SECRETS)


@pytest.fixture
async def client(quickbooks, card, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=TOKEN))
    monkeypatch.setattr(SignInAuth, "renew_access_token", AsyncMock(return_value=TOKEN))
    connection = Connection(quickbooks.Quickbooks, SimpleNamespace(id="sign-in-1"))
    return await quickbooks.Quickbooks.get_client(connection)


async def sign_in(tmp_path) -> httpx.Response:
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = await http.get("/api/oauth/quickbooks/connect")
        state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
        return await http.get("/api/oauth/callback", params={"state": state, "code": "code-1"})


@pytest.mark.parametrize(
    "api_host", ["https://quickbooks.api.intuit.com", "quickbooks.example", "intuit.com"]
)
def test_the_card_takes_only_an_api_host_of_intuit(quickbooks, api_host):
    with pytest.raises(ValidationError, match="The API host is quickbooks.api.intuit.com"):
        quickbooks.Quickbooks.settings_model(
            realm_id=REALM, api_host=api_host, client_id="druks", client_secret="secret"
        )


async def test_a_sign_in_keeps_the_name_of_the_company_of_the_card(card, quickbooks_api, tmp_path):
    quickbooks_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(200, json=USER),
        httpx.Response(200, json={"CompanyInfo": COMPANY, "time": TIME}),
    ]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [(request.method, request.url) for request in quickbooks_api.requests] == [
        ("POST", httpx.URL("https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer")),
        ("GET", httpx.URL(USERINFO)),
        ("GET", httpx.URL(f"{API}/companyinfo/{REALM}", params={"minorversion": 75})),
    ]
    assert quickbooks_api.requests[2].headers["Authorization"] == f"Bearer {TOKEN}"
    [row] = await VaultSecret.list_connections(db_session(), Audience.service("quickbooks"))
    assert row.identity == {
        "sub": USER["sub"],
        "email": "ana@acme.example",
        "company_name": "Acme Plumbing",
    }


async def test_a_sandbox_company_goes_to_the_sandbox_of_intuit(
    quickbooks, quickbooks_api, druks_db, tmp_path
):
    sandbox = {**CARD, "api_host": "sandbox-quickbooks.api.intuit.com"}
    await connect_service("quickbooks", identity=sandbox, secrets=SECRETS)
    quickbooks_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(200, json=USER),
        httpx.Response(200, json={"CompanyInfo": COMPANY, "time": TIME}),
    ]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [request.url.host for request in quickbooks_api.requests] == [
        "oauth.platform.intuit.com",
        "sandbox-accounts.platform.intuit.com",
        "sandbox-quickbooks.api.intuit.com",
    ]


async def test_quickbooks_refusing_the_company_of_the_card_stores_no_sign_in(
    card, quickbooks_api, tmp_path
):
    refusal = fault("Authorization Failure", "120", "AuthorizationFailure: 403")
    quickbooks_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(200, json=USER),
        httpx.Response(403, json=refusal),
    ]

    page = await sign_in(tmp_path)

    assert page.status_code == 400
    assert "HTTP 403: Authorization Failure (code 120): AuthorizationFailure: 403" in page.text
    assert not await VaultSecret.list_connections(db_session(), Audience.service("quickbooks"))


async def test_a_sign_in_fails_when_the_userinfo_of_intuit_names_no_user(
    quickbooks, card, quickbooks_api
):
    quickbooks_api.answers = [httpx.Response(401)]

    with pytest.raises(OauthExchangeError) as raised:
        await quickbooks.Quickbooks.Authentication.get_identity(TOKEN)

    assert str(raised.value) == (
        f"OAuth exchange for 'quickbooks' failed: Druks read no user from {USERINFO}. "
        "Connect it again."
    )


async def test_a_sign_in_fails_when_quickbooks_gives_no_answer(
    quickbooks, card, monkeypatch, caplog
):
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
        await quickbooks.Quickbooks.Authentication.get_identity(TOKEN)

    assert str(raised.value) == (
        "OAuth exchange for 'quickbooks' failed: Druks could not reach QuickBooks. "
        "Connect it again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_intuit_its_json_in_minor_version_75(client, quickbooks_api):
    updated = {**CREATED, **EXPIRY, "SyncToken": "1"}
    quickbooks_api.answers = [
        httpx.Response(200, json={"Item": ITEM, "time": TIME}),
        httpx.Response(200, json={"Estimate": CREATED, "time": TIME}),
        httpx.Response(200, json={"Estimate": updated, "time": TIME}),
        httpx.Response(200, json={"QueryResponse": {}, "time": TIME}),
    ]

    item = await client.get_item("11")
    created = await client.create_estimate(ESTIMATE, request_id="create-1042")
    changed = await client.update_estimate("177", EXPIRY, sync_token="0", request_id="update-1042")
    invoices = await client.list_invoices()

    assert (item, created, changed, invoices) == (ITEM, CREATED, updated, [])
    statement = "SELECT * FROM Invoice STARTPOSITION 1 MAXRESULTS 1000"
    assert [(request.method, request.url) for request in quickbooks_api.requests] == [
        ("GET", httpx.URL(f"{API}/item/11", params={"minorversion": 75})),
        ("POST", httpx.URL(ESTIMATE_URL, params={"minorversion": 75, "requestid": "create-1042"})),
        ("POST", httpx.URL(ESTIMATE_URL, params={"minorversion": 75, "requestid": "update-1042"})),
        ("GET", httpx.URL(f"{API}/query", params={"minorversion": 75, "query": statement})),
    ]
    for request in quickbooks_api.requests:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["Accept"] == "application/json"
    _, create, update, _ = quickbooks_api.requests
    assert [json.loads(request.content) for request in (create, update)] == [
        ESTIMATE,
        {**EXPIRY, "Id": "177", "SyncToken": "0", "sparse": True},
    ]


async def test_a_list_asks_for_the_next_page_until_a_page_holds_fewer_than_1000(
    client, quickbooks_api
):
    customers = [{**CUSTOMER, "Id": str(number)} for number in range(1, 1001)]
    last = {**CUSTOMER, "Id": "1001"}
    quickbooks_api.answers = [
        httpx.Response(200, json={"QueryResponse": {"Customer": customers}, "time": TIME}),
        httpx.Response(200, json={"QueryResponse": {"Customer": [last]}, "time": TIME}),
    ]

    assert await client.list_customers("Active = true") == [*customers, last]

    assert [request.url.params["query"] for request in quickbooks_api.requests] == [
        "SELECT * FROM Customer WHERE Active = true STARTPOSITION 1 MAXRESULTS 1000",
        "SELECT * FROM Customer WHERE Active = true STARTPOSITION 1001 MAXRESULTS 1000",
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(400, json=fault("Stale Object Error", "5010", STALE)),
            f"HTTP 400: Stale Object Error (code 5010): {STALE}",
        ),
        (
            httpx.Response(200, json=fault(INVALID, "6000", AMOUNT)),
            f"a fault: {INVALID} (code 6000): {AMOUNT}",
        ),
        (
            httpx.Response(401, json={"Fault": {"Error": [{"Message": REFUSED, "code": "3200"}]}}),
            f"HTTP 401: {REFUSED} (code 3200)",
        ),
        (httpx.Response(429, text="Too many requests"), "HTTP 429: Too Many Requests"),
    ],
    ids=["stale sync token", "fault in a success", "error with no detail", "rate limit"],
)
async def test_a_refused_call_raises_the_error_of_quickbooks(
    quickbooks, client, quickbooks_api, answer, reason
):
    # A call that QuickBooks answers with 401 goes again with a new token.
    quickbooks_api.answers = [answer, answer]

    with pytest.raises(quickbooks.QuickbooksError) as raised:
        await client.update_estimate("177", EXPIRY, sync_token="0", request_id="update-1042")

    assert str(raised.value) == f"QuickBooks answered POST {ESTIMATE_URL} with {reason}"


def test_a_step_of_an_app_file_takes_the_sign_in_of_quickbooks(quickbooks, tmp_path):
    app_file = tmp_path / "bookkeeping.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
