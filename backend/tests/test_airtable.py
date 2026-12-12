import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import ServiceConnectError

API = "https://api.airtable.com/v0"
TOKEN = "patLeads.secret-airtable-token"
BASE = "appLkNDICXNqxSDhG"
# A name with a space and a slash. Unencoded, the slash would end the name of the table.
TABLE = "Leads / 2026"
TABLE_URL = f"{API}/{BASE}/Leads%20%2F%202026"
ANA = {"id": "recAna", "createdTime": "2026-12-01T10:00:00.000Z", "fields": {"Name": "Ana Lima"}}
BEA = {"id": "recBea", "createdTime": "2026-12-02T10:00:00.000Z", "fields": {"Name": "Bea Costa"}}
# Airtable's answer to a token that does not reach the base. A base that does not exist gets
# the same answer.
NOT_REACHED = {
    "type": "INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND",
    "message": (
        "Invalid permissions, or the requested model was not found. Check that both your user "
        "and your token have the required permissions, and that the model names and/or ids are "
        "correct."
    ),
}


@pytest.fixture
def airtable(declared_services):
    # No app of the suite uses Airtable, so only the tests that need it declare it.
    return import_module("druks.services.airtable")


@pytest.fixture
def airtable_api(monkeypatch):
    """Airtable: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(airtable, monkeypatch):
    card = SimpleNamespace(secrets={"api_key": TOKEN})
    monkeypatch.setattr(airtable.Airtable, "get", AsyncMock(return_value=card))
    return await airtable.Airtable.get_client()


async def test_the_card_refuses_a_token_that_airtable_does_not_accept(airtable, airtable_api):
    error = {"type": "AUTHENTICATION_REQUIRED", "message": "Authentication required"}
    airtable_api.answers = [httpx.Response(401, json={"error": error})]

    with pytest.raises(ServiceConnectError) as raised:
        await airtable.Airtable.verify(airtable.Airtable.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Airtable answered GET {API}/meta/whoami with HTTP 401: "
        "AUTHENTICATION_REQUIRED: Authentication required"
    )


async def test_the_card_refuses_a_token_when_airtable_gives_no_answer(
    airtable, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await airtable.Airtable.verify(airtable.Airtable.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Airtable. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_airtable_its_json_with_the_token(client, airtable_api):
    sales = {"id": BASE, "name": "Sales", "permissionLevel": "create"}
    leads = {"id": "tblLeads", "name": TABLE, "primaryFieldId": "fldName", "fields": []}
    # The client sends the formula in the body, so its braces, quotes, & and # reach Airtable
    # as they are.
    query = {
        "filterByFormula": "AND({Email} = 'ana@example.com', {Stage} != '#2 & #3')",
        "fields": ["Name", "Status"],
        "sort": [{"field": "Name", "direction": "asc"}],
    }
    create = {"records": [{"fields": {"Name": "Bea Costa", "Stage": "#2"}}], "typecast": True}
    update = {"records": [{"id": "recAna", "fields": {"Status": "Contacted"}}]}
    contacted = {**ANA, "fields": {"Name": "Ana Lima", "Status": "Contacted"}}
    airtable_api.answers = [
        httpx.Response(200, json={"bases": [sales]}),
        httpx.Response(200, json={"tables": [leads]}),
        httpx.Response(200, json={"records": [ANA]}),
        httpx.Response(200, json={"records": [BEA]}),
        httpx.Response(200, json={"records": [contacted]}),
    ]

    assert await client.list_bases() == [sales]
    assert await client.list_tables(BASE) == [leads]
    assert await client.list_records(BASE, TABLE, query) == [ANA]
    assert await client.create_records(BASE, TABLE, create) == {"records": [BEA]}
    assert await client.update_records(BASE, TABLE, update) == {"records": [contacted]}

    assert [(request.method, request.url) for request in airtable_api.requests] == [
        ("GET", httpx.URL(f"{API}/meta/bases")),
        ("GET", httpx.URL(f"{API}/meta/bases/{BASE}/tables")),
        ("POST", httpx.URL(f"{TABLE_URL}/listRecords")),
        ("POST", httpx.URL(TABLE_URL)),
        ("PATCH", httpx.URL(TABLE_URL)),
    ]
    assert {request.headers["Authorization"] for request in airtable_api.requests} == {
        f"Bearer {TOKEN}"
    }
    sent = airtable_api.requests[2:]
    assert [json.loads(request.content) for request in sent] == [query, create, update]


async def test_a_list_call_follows_the_offset_until_airtable_gives_none(client, airtable_api):
    sales = {"id": BASE, "name": "Sales", "permissionLevel": "create"}
    hiring = {"id": "appHiring", "name": "Hiring", "permissionLevel": "read"}
    query = {"filterByFormula": "{Status} = 'Open'", "pageSize": 1}
    airtable_api.answers = [
        httpx.Response(200, json={"bases": [sales], "offset": "itrBases/appHiring"}),
        httpx.Response(200, json={"bases": [hiring]}),
        httpx.Response(200, json={"records": [ANA], "offset": "itrRecords/recBea"}),
        httpx.Response(200, json={"records": [BEA]}),
    ]

    assert await client.list_bases() == [sales, hiring]
    assert await client.list_records(BASE, TABLE, query) == [ANA, BEA]

    _, bases, _, records = airtable_api.requests
    assert bases.url == httpx.URL(f"{API}/meta/bases", params={"offset": "itrBases/appHiring"})
    assert json.loads(records.content) == {**query, "offset": "itrRecords/recBea"}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(403, json={"error": NOT_REACHED}),
            f"HTTP 403: INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND: {NOT_REACHED['message']}",
        ),
        (httpx.Response(404, json={"error": {"type": "NOT_FOUND"}}), "HTTP 404: NOT_FOUND"),
        (httpx.Response(404, json={"error": "NOT_FOUND"}), "HTTP 404: NOT_FOUND"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["token that does not reach the base", "error type alone", "error string", "no json"],
)
async def test_a_refused_call_raises_the_error_of_airtable(
    airtable, client, airtable_api, answer, reason
):
    airtable_api.answers = [answer]

    with pytest.raises(airtable.AirtableError) as raised:
        await client.list_records(BASE, TABLE)

    assert str(raised.value) == f"Airtable answered POST {TABLE_URL}/listRecords with {reason}"
