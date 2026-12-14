import json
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
from druks.services import Connection
from druks.testing import asgi_client, configure_app_for_test, make_settings
from pydantic import ValidationError

API = "https://acme.my.salesforce.com/services/data/v68.0"
TOKEN = "secret-salesforce-access-token"
USER_ID = "005Hs00000AbCdEIAV"
CONTACT_ID = "003Hs00000FgHiJIAV"
OPPORTUNITY_ID = "006Hs00000KlMnOIAV"
CONTACT_URL = f"{API}/sobjects/Contact/{CONTACT_ID}"
OPPORTUNITY_URL = f"{API}/sobjects/Opportunity/{OPPORTUNITY_ID}"
UPSERT_URL = f"{API}/sobjects/Contact/Customer_Id__c/C-1042"
CONTACT = {"Id": CONTACT_ID, "Name": "Bea Costa", "Email": "bea@example.com"}
USERINFO = "https://acme.my.salesforce.com/services/oauth2/userinfo"
TOKENS = {
    "access_token": TOKEN,
    "refresh_token": "refresh-token-1",
    "instance_url": "https://acme.my.salesforce.com",
    "id": f"https://login.salesforce.com/id/00DHs000000AbCdMAK/{USER_ID}",
    "token_type": "Bearer",
    "scope": "refresh_token openid profile email api",
}
USER = {
    "sub": f"https://login.salesforce.com/id/00DHs000000AbCdMAK/{USER_ID}",
    "user_id": USER_ID,
    "organization_id": "00DHs000000AbCdMAK",
    "preferred_username": "ana@acme.example",
    "email": "ana@acme.example",
    "name": "Ana Lima",
}
READ_ONLY = (
    "Unable to create/update fields: Amount. Please check the security settings of this field "
    "and verify that it is read/write for your profile or permission set."
)
MATCHES = (
    '["/services/data/v68.0/sobjects/Contact/003Hs00000FgHiJIAV",'
    '"/services/data/v68.0/sobjects/Contact/003Hs00000PqRsTIAV"]'
)
APP_FILE = """
apiVersion: druks/v1
kind: App
name: crm
records:
  - name: Seller
    fields:
      - {name: account, type: salesforce, key: true}
workflows:
  - name: read_contacts
    record: Seller
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s https://acme.my.salesforce.com/services/data/v68.0/query \\
            --get --data-urlencode "q=SELECT Name FROM Contact LIMIT 5" \\
            -H "Authorization: Bearer $SALESFORCE"
        access: [salesforce.api]
"""


def page(*records, locator: str = "", total: int = 0) -> httpx.Response:
    """One page of the answer to a SOQL query that finds ``total`` records, or the records of the
    page. A page before the last names the address of the next page on another host, which the
    client must not follow."""
    body = {"totalSize": total or len(records), "done": not locator, "records": list(records)}
    if locator:
        body["nextRecordsUrl"] = f"https://elsewhere.example/services/data/v68.0/query/{locator}"
    return httpx.Response(200, json=body)


def refusal(status: int, code: str, message: str) -> httpx.Response:
    """An answer of Salesforce that refuses a request with one error."""
    return httpx.Response(status, json=[{"message": message, "errorCode": code, "fields": []}])


@pytest.fixture
def salesforce(declared_services):
    # No app of the suite uses Salesforce, so only the tests that need it declare it.
    module = import_module("druks.services.salesforce")
    service_registry.register(module.Salesforce)
    return module


@pytest.fixture
def salesforce_api(monkeypatch):
    """Salesforce: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def card(salesforce, druks_db):
    return await connect_service(
        "salesforce",
        identity={"my_domain": "acme", "client_id": "druks"},
        secrets={"client_secret": "salesforce-secret"},
    )


@pytest.fixture
async def client(salesforce, card, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=TOKEN))
    connection = Connection(salesforce.Salesforce, SimpleNamespace(id="sign-in-1"))
    return await salesforce.Salesforce.get_client(connection)


async def sign_in(tmp_path) -> httpx.Response:
    settings = make_settings(tmp_path, urls={"endpoint": "https://druks.example"})
    async with asgi_client(configure_app_for_test(settings=settings)) as http:
        consent = await http.get("/api/oauth/salesforce/connect")
        state = dict(parse_qsl(urlparse(consent.headers["location"]).query))["state"]
        return await http.get("/api/oauth/callback", params={"state": state, "code": "code-1"})


@pytest.mark.parametrize(
    "my_domain",
    [
        "https://acme.my.salesforce.com",
        "acme.my.salesforce.com",
        "acme.example#",
        "acme:8443",
        "acme--uat",
        "acme.sandbox",
        "acme--uat.sandbox.my",
    ],
    ids=["address", "host", "other host", "port", "no suffix", "no sandbox", "more of the host"],
)
def test_the_card_takes_only_the_my_domain_name_of_an_org(salesforce, my_domain):
    with pytest.raises(ValidationError, match="The My Domain must be only the first part"):
        salesforce.Salesforce.settings_model(
            my_domain=my_domain, client_id="druks", client_secret="secret"
        )


@pytest.mark.parametrize("my_domain", ["acme", "acme-eu", "acme--uat.sandbox"])
def test_the_card_takes_a_production_org_or_a_sandbox(salesforce, my_domain):
    settings = salesforce.Salesforce.settings_model(
        my_domain=my_domain, client_id="druks", client_secret="secret"
    )

    assert settings.my_domain == my_domain


async def test_a_sign_in_is_the_user_that_the_org_names(card, salesforce_api, tmp_path):
    salesforce_api.answers = [httpx.Response(200, json=TOKENS), httpx.Response(200, json=USER)]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [(request.method, str(request.url)) for request in salesforce_api.requests] == [
        ("POST", "https://acme.my.salesforce.com/services/oauth2/token"),
        ("GET", USERINFO),
    ]
    assert salesforce_api.requests[1].headers["Authorization"] == f"Bearer {TOKEN}"
    [row] = await VaultSecret.list_connections(db_session(), Audience.service("salesforce"))
    assert row.identity == {
        "user_id": USER_ID,
        "organization_id": "00DHs000000AbCdMAK",
        "email": "ana@acme.example",
        "name": "Ana Lima",
    }


async def test_a_sandbox_signs_people_in_at_its_my_domain(
    salesforce, salesforce_api, druks_db, tmp_path
):
    await connect_service(
        "salesforce",
        identity={"my_domain": "acme--uat.sandbox", "client_id": "druks"},
        secrets={"client_secret": "salesforce-secret"},
    )
    salesforce_api.answers = [httpx.Response(200, json=TOKENS), httpx.Response(200, json=USER)]

    assert (await sign_in(tmp_path)).status_code == 200

    assert [str(request.url) for request in salesforce_api.requests] == [
        "https://acme--uat.sandbox.my.salesforce.com/services/oauth2/token",
        "https://acme--uat.sandbox.my.salesforce.com/services/oauth2/userinfo",
    ]


async def test_the_org_refusing_the_userinfo_stores_no_sign_in(card, salesforce_api, tmp_path):
    salesforce_api.answers = [
        httpx.Response(200, json=TOKENS),
        httpx.Response(403, text="Bad_OAuth_Token"),
    ]

    page = await sign_in(tmp_path)

    assert page.status_code == 400
    assert f"Druks read no user from {USERINFO}" in page.text
    assert not await VaultSecret.list_connections(db_session(), Audience.service("salesforce"))


async def test_each_call_sends_salesforce_its_json_with_the_access_token(client, salesforce_api):
    contact = {"LastName": "Costa", "Email": "bea@example.com"}
    stage = {"StageName": "Closed Won"}
    created = {"id": CONTACT_ID, "success": True, "errors": []}
    upserted = {**created, "created": True}
    soql = "SELECT Id, Name, Email FROM Contact WHERE Email = 'bea@example.com' LIMIT 1"
    salesforce_api.answers = [
        page(CONTACT),
        httpx.Response(200, json=CONTACT),
        httpx.Response(201, json=created),
        httpx.Response(204),
        httpx.Response(201, json=upserted),
    ]

    assert await client.query(soql) == [CONTACT]
    assert await client.get_record("Contact", CONTACT_ID, fields=["Name", "Email"]) == CONTACT
    assert await client.create_record("Contact", contact) == created
    await client.update_record("Opportunity", OPPORTUNITY_ID, stage)
    assert await client.upsert_record("Contact", "Customer_Id__c", "C-1042", contact) == upserted

    assert [(request.method, request.url) for request in salesforce_api.requests] == [
        ("GET", httpx.URL(f"{API}/query", params={"q": soql})),
        ("GET", httpx.URL(CONTACT_URL, params={"fields": "Name,Email"})),
        ("POST", httpx.URL(f"{API}/sobjects/Contact")),
        ("PATCH", httpx.URL(OPPORTUNITY_URL)),
        ("PATCH", httpx.URL(UPSERT_URL)),
    ]
    assert {request.headers["Authorization"] for request in salesforce_api.requests} == {
        f"Bearer {TOKEN}"
    }
    _, _, create, update, upsert = salesforce_api.requests
    assert [json.loads(request.content) for request in (create, update, upsert)] == [
        contact,
        stage,
        contact,
    ]


async def test_a_query_asks_the_host_of_the_org_for_the_page_after_each_locator(
    client, salesforce_api
):
    second = {"Id": "003Hs00000PqRsTIAV", "Name": "Caio Dias", "Email": "caio@example.com"}
    locator = "01gHs00000AbCdEIAV-2000"
    salesforce_api.answers = [page(CONTACT, locator=locator, total=2), page(second, total=2)]

    assert await client.query("SELECT Id, Name, Email FROM Contact") == [CONTACT, second]

    assert [request.url for request in salesforce_api.requests] == [
        httpx.URL(f"{API}/query", params={"q": "SELECT Id, Name, Email FROM Contact"}),
        httpx.URL(f"{API}/query/{locator}"),
    ]


@pytest.mark.parametrize(
    ("max_records", "answer"),
    [
        (2000, page(CONTACT, locator="01gHs00000AbCdEIAV-2000", total=2001)),
        (1, page(CONTACT, CONTACT)),
    ],
    ids=["more pages", "one page"],
)
async def test_a_query_that_finds_more_than_max_records_raises(
    salesforce, client, salesforce_api, max_records, answer
):
    salesforce_api.answers = [answer]

    with pytest.raises(salesforce.SalesforceError) as raised:
        await client.query("SELECT Id, Name, Email FROM Contact", max_records=max_records)

    total = json.loads(answer.content)["totalSize"]
    assert str(raised.value) == (
        f"The query finds {total} records, more than {max_records}. Give it a LIMIT, or a "
        "larger max_records."
    )
    assert len(salesforce_api.requests) == 1


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refusal(400, "INVALID_FIELD_FOR_INSERT_UPDATE", READ_ONLY),
            f"HTTP 400: INVALID_FIELD_FOR_INSERT_UPDATE: {READ_ONLY}",
        ),
        (
            refusal(404, "ENTITY_IS_DELETED", "entity is deleted"),
            "HTTP 404: ENTITY_IS_DELETED: entity is deleted",
        ),
        (
            refusal(403, "REQUEST_LIMIT_EXCEEDED", "TotalRequests Limit exceeded."),
            "HTTP 403: REQUEST_LIMIT_EXCEEDED: TotalRequests Limit exceeded.",
        ),
    ],
    ids=["field permission", "deleted record", "request limit"],
)
async def test_a_refused_call_raises_the_error_of_salesforce(
    salesforce, client, salesforce_api, answer, reason
):
    salesforce_api.answers = [answer]

    with pytest.raises(salesforce.SalesforceError) as raised:
        await client.update_record("Opportunity", OPPORTUNITY_ID, {"Amount": 1200})

    assert str(raised.value) == f"Salesforce answered PATCH {OPPORTUNITY_URL} with {reason}"


async def test_an_upsert_of_an_external_id_that_two_records_hold_raises_both(
    salesforce, client, salesforce_api
):
    salesforce_api.answers = [httpx.Response(300, text=MATCHES)]

    with pytest.raises(salesforce.SalesforceError) as raised:
        await client.upsert_record("Contact", "Customer_Id__c", "C-1042", {"LastName": "Costa"})

    assert str(raised.value) == (
        f"Salesforce answered PATCH {UPSERT_URL} with HTTP 300: More than one record has this "
        f"external ID: {MATCHES}"
    )


def test_a_step_of_an_app_file_takes_the_sign_in_of_salesforce(salesforce, tmp_path):
    app_file = tmp_path / "crm.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
