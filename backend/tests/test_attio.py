import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import ServiceConnectError

API = "https://api.attio.com"
RECORDS = f"{API}/v2/objects/companies/records"
TOKEN = "secret-attio-token"
ACME_ID = "bf071e1f-6035-429d-b874-d83ea64ea13b"
ACME = {
    "id": {
        "workspace_id": "14beef7a-99f7-4534-a87e-70b564330a4c",
        "object_id": "97052eb9-e65e-443f-a297-f2d9a4a7f795",
        "record_id": ACME_ID,
    },
    "values": {
        "domains": [
            {"domain": "acme.com", "attribute_type": "domain"},
            {"domain": "acme.io", "attribute_type": "domain"},
        ],
    },
}
ACME_VALUES = {"data": {"values": {"name": "Acme", "domains": ["acme.com", "acme.io"]}}}
DENIED = "You do not have the necessary permissions to create or update records of this object."


def listed(*records) -> httpx.Response:
    """One page of the answer of a query of Attio."""
    return httpx.Response(200, json={"data": list(records)})


@pytest.fixture
def attio(declared_services):
    # No app of the suite uses Attio, so only the tests that need it declare it.
    return import_module("druks.services.attio")


@pytest.fixture
def attio_api(monkeypatch):
    """Attio: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(attio, monkeypatch):
    card = SimpleNamespace(identity={"workspace_name": "Acme"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(attio.Attio, "get", AsyncMock(return_value=card))
    return await attio.Attio.get_client()


async def test_the_card_names_the_workspace_of_the_access_token(attio, attio_api):
    token = {
        "active": True,
        "scope": "record_permission:read object_configuration:read note:read-write",
        "token_type": "Bearer",
        "token_level": "workspace",
        "workspace_name": "Acme",
        "workspace_slug": "acme",
    }
    attio_api.answers = [httpx.Response(200, json=token)]

    assert await attio.Attio.verify(attio.Attio.settings_model(api_key=TOKEN)) == {
        "workspace_name": "Acme"
    }

    [request] = attio_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/v2/self")
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(200, json={"active": False}),
            "Attio does not know this access token. Paste an access token of your workspace.",
        ),
        (
            httpx.Response(503, text="<html>Service unavailable</html>"),
            f"Attio answered GET {API}/v2/self with HTTP 503: Service Unavailable",
        ),
    ],
    ids=["unknown token", "unavailable"],
)
async def test_the_card_refuses_a_token_that_attio_does_not_accept(
    attio, attio_api, answer, reason
):
    attio_api.answers = [answer]

    with pytest.raises(ServiceConnectError) as raised:
        await attio.Attio.verify(attio.Attio.settings_model(api_key=TOKEN))

    assert str(raised.value) == reason


async def test_the_card_refuses_a_token_when_attio_gives_no_answer(attio, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await attio.Attio.verify(attio.Attio.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Attio. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_attio_its_json_with_the_access_token(client, attio_api):
    query = {"filter": {"domains": {"domain": {"$eq": "acme.com"}}}}
    entry = {
        "data": {
            "parent_object": "companies",
            "parent_record_id": ACME_ID,
            "entry_values": {"stage": "Lead"},
        },
    }
    note = {
        "data": {
            "parent_object": "companies",
            "parent_record_id": ACME_ID,
            "title": "Intro call",
            "format": "markdown",
            "content": "## Next steps\n\n- Send the proposal",
        },
    }
    added = {"data": {"id": {"entry_id": "2e6e29ea-c4e0-4f44-842d-78a891f8c156"}}}
    written = {"data": {"id": {"note_id": "ff3f3bd4-40f4-4f80-8187-cd02385af424"}}}
    attio_api.answers = [
        listed(ACME),
        httpx.Response(200, json={"data": ACME}),
        httpx.Response(200, json=added),
        httpx.Response(200, json=written),
    ]

    assert await client.query_records("companies", query) == [ACME]
    assert await client.assert_record(
        "companies", "domains", ACME_VALUES, multiselect_values="add"
    ) == {"data": ACME}
    # A slug that an app passes cannot leave the path of its list.
    assert await client.assert_entry("../objects/people", entry) == added
    assert await client.create_note(note) == written

    assert [(request.method, request.url) for request in attio_api.requests] == [
        ("POST", httpx.URL(f"{RECORDS}/query")),
        (
            "PUT",
            httpx.URL(
                RECORDS,
                params={"matching_attribute": "domains", "multiselect_values": "add"},
            ),
        ),
        (
            "PUT",
            httpx.URL(
                f"{API}/v2/lists/..%2Fobjects%2Fpeople/entries",
                params={"multiselect_values": "replace"},
            ),
        ),
        ("POST", httpx.URL(f"{API}/v2/notes")),
    ]
    assert {request.headers["Authorization"] for request in attio_api.requests} == {
        f"Bearer {TOKEN}"
    }
    assert [json.loads(request.content) for request in attio_api.requests] == [
        {**query, "limit": 500, "offset": 0},
        ACME_VALUES,
        entry,
        note,
    ]


async def test_a_query_reads_pages_until_a_page_holds_fewer_records_than_the_limit(
    client, attio_api
):
    records = [{"id": {"record_id": f"record-{number}"}} for number in range(501)]
    attio_api.answers = [listed(*records[:500]), listed(records[500])]

    assert await client.query_records("companies") == records

    assert [json.loads(request.content) for request in attio_api.requests] == [
        {"limit": 500, "offset": 0},
        {"limit": 500, "offset": 500},
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                403,
                json={
                    "status_code": 403,
                    "type": "auth_error",
                    "code": "unauthorized",
                    "message": DENIED,
                },
            ),
            f"HTTP 403: unauthorized: {DENIED}",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["missing scope", "page with no json"],
)
async def test_a_refused_call_raises_the_message_of_attio(attio, client, attio_api, answer, reason):
    attio_api.answers = [answer]

    with pytest.raises(attio.AttioError) as raised:
        await client.assert_record("companies", "domains", ACME_VALUES)

    assert str(raised.value) == f"Attio answered PUT {RECORDS} with {reason}"
