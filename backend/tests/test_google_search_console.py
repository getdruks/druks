import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection
from druks.services.google import GoogleError

API = "https://searchconsole.googleapis.com/webmasters/v3"
ACCESS_TOKEN = "ya29.a0-search-console-token"
NOVEMBER = {"startDate": "2026-11-01", "endDate": "2026-11-30"}


@pytest.fixture
def google_search_console(declared_services):
    # No app of the suite uses the service, so only these tests declare it.
    return import_module("druks.services.google_search_console").GoogleSearchConsole


@pytest.fixture
def google_api(monkeypatch):
    """Google: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(google_search_console, monkeypatch):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=ACCESS_TOKEN))
    connection = Connection(google_search_console, SimpleNamespace(id="sign-in-1"))
    return await google_search_console.get_client(connection)


async def test_each_call_sends_google_its_json_with_the_token_of_the_sign_in(client, google_api):
    sites = [
        {"siteUrl": "https://example.com/", "permissionLevel": "siteOwner"},
        {"siteUrl": "sc-domain:example.com", "permissionLevel": "siteRestrictedUser"},
    ]
    top_pages = [
        {"keys": ["https://example.com/pricing"], "clicks": 31, "impressions": 412},
        {"keys": ["https://example.com/"], "clicks": 18, "impressions": 950},
    ]
    query = {
        **NOVEMBER,
        "dimensions": ["page"],
        "dimensionFilterGroups": [
            {
                "filters": [
                    {"dimension": "country", "operator": "equals", "expression": "che"},
                    {"dimension": "device", "operator": "equals", "expression": "MOBILE"},
                ]
            }
        ],
        "rowLimit": 2,
    }
    answered = {"rows": top_pages, "responseAggregationType": "byPage"}
    google_api.answers = [
        httpx.Response(200, json={"siteEntry": sites}),
        httpx.Response(200, json=answered),
        httpx.Response(200, json=answered),
    ]

    assert await client.list_sites() == sites
    # Google gives each row that the query asks for, so the client asks for no other page.
    assert await client.query_search_analytics("https://example.com/", query) == top_pages
    assert await client.query_search_analytics("sc-domain:example.com", query) == top_pages

    # Each property goes into the path whole, as one segment.
    assert [(request.method, str(request.url)) for request in google_api.requests] == [
        ("GET", f"{API}/sites"),
        ("POST", f"{API}/sites/https%3A%2F%2Fexample.com%2F/searchAnalytics/query"),
        ("POST", f"{API}/sites/sc-domain%3Aexample.com/searchAnalytics/query"),
    ]
    assert {request.headers["Authorization"] for request in google_api.requests} == {
        f"Bearer {ACCESS_TOKEN}"
    }
    queried = google_api.requests[1:]
    assert [json.loads(request.content) for request in queried] == [{**query, "startRow": 0}] * 2


async def test_a_query_above_25000_rows_reads_pages_until_a_page_holds_fewer_rows(
    client, google_api
):
    rows = [{"keys": [f"query {number}"], "clicks": 1} for number in range(25_003)]
    query = {**NOVEMBER, "dimensions": ["query"], "rowLimit": 30_000, "startRow": 100}
    google_api.answers = [
        httpx.Response(200, json={"rows": rows[:25_000]}),
        httpx.Response(200, json={"rows": rows[25_000:]}),
    ]

    assert await client.query_search_analytics("sc-domain:example.com", query) == rows

    # The second page asks only for the rows that the row limit still allows.
    assert [json.loads(request.content) for request in google_api.requests] == [
        {**query, "rowLimit": 25_000, "startRow": 100},
        {**query, "rowLimit": 5_000, "startRow": 25_100},
    ]


@pytest.mark.parametrize("row_limit", [0, -1])
async def test_a_nonpositive_row_limit_fails_before_the_request(client, google_api, row_limit):
    with pytest.raises(GoogleError, match="rowLimit must be positive"):
        await client.query_search_analytics(
            "sc-domain:example.com", {**NOVEMBER, "rowLimit": row_limit}
        )

    assert google_api.requests == []


async def test_an_answer_that_leaves_out_its_list_gives_no_sites_and_no_rows(client, google_api):
    google_api.answers = [
        httpx.Response(200, json={}),
        httpx.Response(200, json={"responseAggregationType": "byProperty"}),
    ]

    assert await client.list_sites() == []
    assert await client.query_search_analytics("sc-domain:example.com", NOVEMBER) == []
