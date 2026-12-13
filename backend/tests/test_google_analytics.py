import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

PROPERTY = "https://analyticsdata.googleapis.com/v1beta/properties/123456789"
ACCESS_TOKEN = "ya29.a0-analytics-token"
SESSIONS = {
    "dateRanges": [{"startDate": "28daysAgo", "endDate": "yesterday"}],
    "dimensions": [{"name": "sessionDefaultChannelGroup"}],
    "metrics": [{"name": "sessions"}],
}
HEADERS = {
    "dimensionHeaders": [{"name": "sessionDefaultChannelGroup"}],
    "metricHeaders": [{"name": "sessions", "type": "TYPE_INTEGER"}],
    "metadata": {"currencyCode": "CHF", "timeZone": "Europe/Zurich"},
    "kind": "analyticsData#runReport",
}
SEARCH = {"dimensionValues": [{"value": "Organic Search"}], "metricValues": [{"value": "812"}]}
DIRECT = {"dimensionValues": [{"value": "Direct"}], "metricValues": [{"value": "431"}]}
EMAIL = {"dimensionValues": [{"value": "Email"}], "metricValues": [{"value": "97"}]}


@pytest.fixture
def google(monkeypatch):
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
async def analytics(declared_services, monkeypatch):
    # No app of the suite uses Google Analytics, so only these tests declare it.
    google_analytics = import_module("druks.services.google_analytics").GoogleAnalytics
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=ACCESS_TOKEN))
    return await google_analytics.get_client(
        Connection(google_analytics, SimpleNamespace(id="sign-in-1"))
    )


async def test_each_call_sends_google_its_json_with_the_token_of_the_sign_in(analytics, google):
    top_channels = {
        **SESSIONS,
        "orderBys": [{"metric": {"metricName": "sessions"}, "desc": True}],
        "limit": 2,
        "returnPropertyQuota": True,
    }
    report = {
        **HEADERS,
        "rows": [SEARCH, DIRECT],
        "rowCount": 3,
        "propertyQuota": {"tokensPerDay": {"consumed": 12, "remaining": 199988}},
    }
    users_by_country = {"dimensions": [{"name": "country"}], "metrics": [{"name": "activeUsers"}]}
    realtime_report = {
        "dimensionHeaders": [{"name": "country"}],
        "metricHeaders": [{"name": "activeUsers", "type": "TYPE_INTEGER"}],
        "rows": [{"dimensionValues": [{"value": "Switzerland"}], "metricValues": [{"value": "4"}]}],
        "rowCount": 1,
        "kind": "analyticsData#runRealtimeReport",
    }
    metadata = {
        "name": "properties/123456789/metadata",
        "dimensions": [{"apiName": "sessionDefaultChannelGroup"}],
        "metrics": [{"apiName": "sessions"}, {"apiName": "customEvent:levels_unlocked"}],
    }
    google.answers = [
        httpx.Response(200, json=report),
        httpx.Response(200, json=realtime_report),
        httpx.Response(200, json=metadata),
    ]

    # With a limit, the report is one request, though Google counts more rows.
    assert await analytics.run_report("123456789", top_channels) == report
    assert await analytics.run_realtime_report("123456789", users_by_country) == realtime_report
    assert await analytics.get_metadata("123456789") == metadata

    assert [(request.method, request.url) for request in google.requests] == [
        ("POST", httpx.URL(f"{PROPERTY}:runReport")),
        ("POST", httpx.URL(f"{PROPERTY}:runRealtimeReport")),
        ("GET", httpx.URL(f"{PROPERTY}/metadata")),
    ]
    assert {request.headers["Authorization"] for request in google.requests} == {
        f"Bearer {ACCESS_TOKEN}"
    }
    report_request, realtime_request, _ = google.requests
    assert json.loads(report_request.content) == top_channels
    assert json.loads(realtime_request.content) == users_by_country


async def test_a_report_without_a_limit_reads_each_page_until_it_holds_the_row_count(
    analytics, google
):
    first_page = {
        **HEADERS,
        "rows": [SEARCH, DIRECT],
        "rowCount": 13,
        "propertyQuota": {"tokensPerDay": {"consumed": 10, "remaining": 199990}},
    }
    last_page = {
        **HEADERS,
        "rows": [EMAIL],
        "rowCount": 13,
        "propertyQuota": {"tokensPerDay": {"consumed": 10, "remaining": 199980}},
    }
    google.answers = [httpx.Response(200, json=first_page), httpx.Response(200, json=last_page)]
    sessions_after_ten = {**SESSIONS, "offset": "10", "returnPropertyQuota": True}

    assert await analytics.run_report("123456789", sessions_after_ten) == {
        **last_page,
        "rows": [SEARCH, DIRECT, EMAIL],
    }

    # Each page asks for the most rows that Google gives, after the rows of the pages before.
    assert [json.loads(request.content) for request in google.requests] == [
        {**sessions_after_ten, "limit": 250000},
        {**sessions_after_ten, "offset": 12, "limit": 250000},
    ]


async def test_an_empty_later_page_keeps_the_rows_and_the_last_quota(analytics, google):
    first_page = {**HEADERS, "rows": [SEARCH], "rowCount": 2}
    last_page = {**HEADERS, "propertyQuota": {"tokensPerDay": {"remaining": 10}}}
    google.answers = [httpx.Response(200, json=first_page), httpx.Response(200, json=last_page)]

    report = await analytics.run_report("123456789", {**SESSIONS, "returnPropertyQuota": True})

    assert report == {**last_page, "rows": [SEARCH]}


async def test_a_report_with_no_rows_is_the_answer_of_google(analytics, google):
    # Google leaves rows and rowCount out of a report that has no rows.
    google.answers = [httpx.Response(200, json=HEADERS)]

    assert await analytics.run_report("123456789", SESSIONS) == HEADERS
