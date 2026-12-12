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

API = "https://api.hubapi.com/crm/objects/2026-09"
KEY = "pat-na1-secret-service-key"
ANA = {
    "id": "101",
    "properties": {"email": "ana@example.com", "firstname": "Ana", "phone": None},
    "createdAt": "2026-12-01T10:00:00.000Z",
    "updatedAt": "2026-12-01T10:00:00.000Z",
    "archived": False,
}
BO = {**ANA, "id": "102", "properties": {"email": "bo@example.com", "firstname": "Bo"}}
ACME = {**ANA, "id": "201", "properties": {"name": "Acme", "domain": "acme.example"}}
DEAL = {**ANA, "id": "301", "properties": {"dealname": "Order 1042", "dealstage": "qualified"}}
COMPANY = [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 341}]
APP_FILE = """
apiVersion: druks/v1
kind: App
name: deals
workflows:
  - name: find_contact
    runs: {onDemand: true}
    steps:
      - name: search
        run: |
          curl -s -X POST https://api.hubapi.com/crm/objects/2026-09/contacts/search \\
            -H "Authorization: Bearer $HUBSPOT_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"query": "ana@example.com"}'
        secrets: [hubspot.api_key]
"""


def found(*results, after="") -> httpx.Response:
    """One page of a search of HubSpot."""
    page = {"results": list(results)}
    if after:
        page["paging"] = {"next": {"after": after}}
    return httpx.Response(200, json=page)


def refused(status: int, category: str, message: str) -> httpx.Response:
    """HubSpot's error JSON."""
    body = {
        "status": "error",
        "message": message,
        "correlationId": "aeb5f871-7f07-4993-9211-075dc63e7cbf",
        "category": category,
    }
    return httpx.Response(status, json=body)


@pytest.fixture
def hubspot(declared_services):
    # No app of the suite uses HubSpot, so only the tests that need it declare it.
    module = import_module("druks.services.hubspot")
    service_registry.register(module.Hubspot)
    return module


@pytest.fixture
def hubspot_api(monkeypatch):
    """HubSpot: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(hubspot, monkeypatch):
    card = SimpleNamespace(identity={}, secrets={"api_key": KEY})
    monkeypatch.setattr(hubspot.Hubspot, "get", AsyncMock(return_value=card))
    return await hubspot.Hubspot.get_client()


async def test_the_card_checks_the_key_with_a_read_of_one_contact(hubspot, hubspot_api):
    hubspot_api.answers = [httpx.Response(200, json={"results": [ANA]})]

    assert await hubspot.Hubspot.verify(hubspot.Hubspot.settings_model(api_key=KEY)) == {}

    [request] = hubspot_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/contacts?limit=1")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(401, "INVALID_AUTHENTICATION", "Authentication credentials not found."),
            "HTTP 401: Authentication credentials not found. Paste the current service key on "
            "the HubSpot card.",
        ),
        (
            refused(
                403,
                "MISSING_SCOPES",
                "This app hasn't been granted all required scopes to make this call.",
            ),
            "HTTP 403: This app hasn't been granted all required scopes to make this call.",
        ),
    ],
    ids=["unauthorized", "missing scope"],
)
async def test_the_card_refuses_a_key_that_hubspot_does_not_accept(
    hubspot, hubspot_api, answer, reason
):
    hubspot_api.answers = [answer]

    with pytest.raises(ServiceConnectError) as raised:
        await hubspot.Hubspot.verify(hubspot.Hubspot.settings_model(api_key=KEY))

    assert str(raised.value) == f"HubSpot answered GET {API}/contacts with {reason}"


async def test_the_card_refuses_a_key_when_hubspot_gives_no_answer(hubspot, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await hubspot.Hubspot.verify(hubspot.Hubspot.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach HubSpot. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_hubspot_its_json_with_the_service_key(client, hubspot_api):
    by_email = {
        "filterGroups": [
            {"filters": [{"propertyName": "email", "operator": "EQ", "value": "ana@example.com"}]}
        ],
        "properties": ["email", "firstname", "phone"],
    }
    by_domain = {
        "filterGroups": [
            {"filters": [{"propertyName": "domain", "operator": "EQ", "value": "acme.example"}]}
        ]
    }
    create = {
        "properties": {"dealname": "Order 1042", "dealstage": "qualified", "order_id": "1042"},
        "associations": [
            {
                "to": {"id": "101"},
                "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 3}],
            }
        ],
    }
    update = {"properties": {"dealstage": "closedwon", "amount": "1500.00"}}
    updated = {**DEAL, "properties": {**DEAL["properties"], **update["properties"]}}
    associated = {
        "fromObjectTypeId": "0-3",
        "fromObjectId": "301",
        "toObjectTypeId": "0-2",
        "toObjectId": "201",
        "labels": [],
    }
    hubspot_api.answers = [
        found(ANA),
        found(ACME),
        httpx.Response(200, json=ANA),
        httpx.Response(200, json=ACME),
        httpx.Response(201, json=DEAL),
        httpx.Response(200, json=updated),
        httpx.Response(201, json=associated),
    ]

    assert await client.search_contacts(by_email) == [ANA]
    assert await client.search_companies(by_domain) == [ACME]
    assert await client.get_contact("101", ["email", "phone"]) == ANA
    # An id from outside, such as a form, stays in its own segment of the path.
    assert await client.get_company("201/../202") == ACME
    assert await client.create_deal(create) == DEAL
    assert await client.update_deal("301", update) == updated
    assert await client.associate_deal("301", "companies", "201", COMPANY) == associated

    assert [(request.method, str(request.url)) for request in hubspot_api.requests] == [
        ("POST", f"{API}/contacts/search"),
        ("POST", f"{API}/companies/search"),
        ("GET", f"{API}/contacts/101?properties=email&properties=phone"),
        ("GET", f"{API}/companies/201%2F..%2F202"),
        ("POST", f"{API}/deals"),
        ("PATCH", f"{API}/deals/301"),
        ("PUT", f"{API}/deals/301/associations/companies/201"),
    ]
    assert {request.headers["Authorization"] for request in hubspot_api.requests} == {
        f"Bearer {KEY}"
    }
    contacts, companies, contact, company, *written = hubspot_api.requests
    assert not contact.content and not company.content
    assert [json.loads(request.content) for request in (contacts, companies, *written)] == [
        {**by_email, "limit": 200},
        {**by_domain, "limit": 200},
        create,
        update,
        COMPANY,
    ]


async def test_a_search_follows_paging_next_after_until_hubspot_gives_no_next_page(
    client, hubspot_api
):
    by_query = {"query": "example.com", "properties": ["email", "firstname"]}
    hubspot_api.answers = [found(ANA, after="200"), found(BO)]

    assert await client.search_contacts(by_query) == [ANA, BO]

    assert [json.loads(request.content) for request in hubspot_api.requests] == [
        {**by_query, "limit": 200},
        {**by_query, "limit": 200, "after": "200"},
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(400, "VALIDATION_ERROR", "No company with ID 999 exists."),
            "HTTP 400: No company with ID 999 exists.",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["association to a missing company", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_hubspot(
    hubspot, client, hubspot_api, answer, reason
):
    hubspot_api.answers = [answer]

    with pytest.raises(hubspot.HubspotError) as raised:
        await client.associate_deal("301", "companies", "999", COMPANY)

    assert str(raised.value) == (
        f"HubSpot answered PUT {API}/deals/301/associations/companies/999 with {reason}"
    )


def test_a_step_of_an_app_file_takes_the_service_key_of_hubspot(hubspot, tmp_path):
    app_file = tmp_path / "deals.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
