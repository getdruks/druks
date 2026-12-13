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
from pydantic import ValidationError

HOST = "eu.posthog.com"
API = f"https://{HOST}/api/projects/12345"
KEY = "phx_secret-posthog-key"
QUERY_ID = "2fbd4b19413342a4ad08c307155187bc"
PROJECT = {"id": 12345, "name": "Acme web", "timezone": "Europe/Berlin"}
SIGNUPS = {"id": 501, "short_id": "Xk3pQr7T", "name": "Weekly signups", "saved": True}
CHECKOUT = {"id": 502, "short_id": "Bm9wLs2N", "name": "Checkout funnel", "saved": True}
HOGQL = {
    "kind": "HogQLQuery",
    "query": (
        "select event, count(), any(properties.plan) from events"
        " where timestamp > now() - interval 7 day group by event limit 10"
    ),
}
# An event with no plan keeps PostHog's null.
ROWS = {
    "columns": ["event", "count()", "any(properties.plan)"],
    "types": [
        ["event", "String"],
        ["count()", "UInt64"],
        ["any(properties.plan)", "Nullable(String)"],
    ],
    "results": [["$pageview", 1520, "pro"], ["signed_up", 37, None]],
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: metrics
workflows:
  - name: count_events
    runs: {onDemand: true}
    steps:
      - name: count
        run: |
          curl -s "https://$POSTHOG_API_HOST/api/projects/$POSTHOG_PROJECT_ID/query/" \\
            -H "Authorization: Bearer $POSTHOG_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"query": {"kind": "HogQLQuery", "query": "select count() from events"}}'
        secrets: [posthog.api_key]
"""


def listed(*insights, offset: int = 0) -> httpx.Response:
    """One page of PostHog's list of insights. ``next`` is null on the last page."""
    next_link = None
    if offset:
        # The link names another host, so a client that follows it would send the key there.
        next_link = f"https://elsewhere.example/api/projects/12345/insights/?offset={offset}"
    page = {"count": 2, "next": next_link, "previous": None, "results": list(insights)}
    return httpx.Response(200, json=page)


@pytest.fixture
def posthog(declared_services):
    # No app of the suite uses PostHog, so only the tests that need it declare it.
    module = import_module("druks.services.posthog")
    service_registry.register(module.Posthog)
    return module


@pytest.fixture
def posthog_api(monkeypatch):
    """PostHog: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(posthog):
    return posthog.Posthog.settings_model(api_host=HOST, project_id="12345", api_key=KEY)


@pytest.fixture
async def client(posthog, monkeypatch):
    card = SimpleNamespace(
        identity={"api_host": HOST, "project_id": "12345", "project_name": "Acme web"},
        secrets={"api_key": KEY},
    )
    monkeypatch.setattr(posthog.Posthog, "get", AsyncMock(return_value=card))
    return await posthog.Posthog.get_client()


@pytest.mark.parametrize("project_id", ["0", "-1"])
def test_the_card_requires_a_positive_project_id(posthog, project_id):
    with pytest.raises(ValidationError, match="project_id"):
        posthog.Posthog.settings_model(api_host=HOST, project_id=project_id, api_key=KEY)


@pytest.mark.parametrize(
    "api_host",
    [
        "https://eu.posthog.com",
        "eu.posthog.com/project/12345",
        "eu.posthog.com:8000",
        "eu.posthog.com#",
    ],
    ids=["address", "path", "port", "fragment"],
)
def test_the_card_takes_only_a_host_name(posthog, api_host):
    with pytest.raises(ValidationError, match="The API host must be a host name"):
        posthog.Posthog.settings_model(api_host=api_host, project_id="12345", api_key=KEY)


async def test_the_card_names_the_project_of_the_key(posthog, settings, posthog_api):
    posthog_api.answers = [httpx.Response(200, json=PROJECT)]

    assert await posthog.Posthog.verify(settings) == {"project_name": "Acme web"}

    [request] = posthog_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/")
    assert request.headers["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                401,
                json={
                    "type": "authentication_error",
                    "code": "authentication_failed",
                    "detail": "Personal API key found in request Authorization header is invalid.",
                    "attr": None,
                },
            ),
            "HTTP 401: authentication_failed: Personal API key found in request Authorization "
            "header is invalid.",
        ),
        (
            httpx.Response(
                403,
                json={
                    "type": "authentication_error",
                    "code": "permission_denied",
                    "detail": "API key does not have access to the requested project: ID 12345.",
                    "attr": None,
                },
            ),
            "HTTP 403: permission_denied: API key does not have access to the requested "
            "project: ID 12345.",
        ),
    ],
    ids=["project token", "key of another project"],
)
async def test_the_card_refuses_a_key_that_posthog_does_not_accept(
    posthog, settings, posthog_api, answer, reason
):
    posthog_api.answers = [answer]

    with pytest.raises(ServiceConnectError) as raised:
        await posthog.Posthog.verify(settings)

    assert str(raised.value) == f"PostHog answered GET {API}/ with {reason}"


async def test_the_card_refuses_a_key_when_posthog_gives_no_answer(
    posthog, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await posthog.Posthog.verify(settings)

    assert str(raised.value) == "Druks could not reach PostHog. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_posthog_its_json_with_the_key(client, posthog_api):
    running = {"query_status": {"id": QUERY_ID, "team_id": 12345, "complete": False}}
    complete = {
        "query_status": {
            "id": QUERY_ID,
            "team_id": 12345,
            "complete": True,
            "error": False,
            "results": ROWS,
        },
    }
    posthog_api.answers = [
        httpx.Response(
            200,
            json={
                **PROJECT,
                "live_events_token": "private",
                "heatmaps_screenshot_secret": "private",
                "api_token": "private",
            },
        ),
        listed(SIGNUPS),
        httpx.Response(200, json=ROWS),
        httpx.Response(202, json=running),
        httpx.Response(200, json=complete),
    ]

    assert await client.get_project() == PROJECT
    assert await client.list_insights({"saved": True, "basic": True}) == [SIGNUPS]
    assert await client.query(HOGQL) == ROWS
    assert await client.query(HOGQL, refresh="async") == running
    assert await client.get_query_status(QUERY_ID) == complete

    assert [(request.method, request.url) for request in posthog_api.requests] == [
        ("GET", httpx.URL(f"{API}/")),
        ("GET", httpx.URL(f"{API}/insights/", params={"saved": True, "basic": True})),
        ("POST", httpx.URL(f"{API}/query/")),
        ("POST", httpx.URL(f"{API}/query/")),
        ("GET", httpx.URL(f"{API}/query/{QUERY_ID}/")),
    ]
    assert {request.headers["Authorization"] for request in posthog_api.requests} == {
        f"Bearer {KEY}"
    }
    queries = posthog_api.requests[2:4]
    assert [json.loads(request.content) for request in queries] == [
        {"query": HOGQL, "refresh": "blocking"},
        {"query": HOGQL, "refresh": "async"},
    ]


async def test_a_list_follows_the_offset_of_next_until_posthog_gives_none(client, posthog_api):
    posthog_api.answers = [listed(SIGNUPS, offset=100), listed(CHECKOUT)]

    assert await client.list_insights({"saved": True}) == [SIGNUPS, CHECKOUT]

    assert [request.url for request in posthog_api.requests] == [
        httpx.URL(f"{API}/insights/", params={"saved": True}),
        httpx.URL(f"{API}/insights/", params={"saved": True, "offset": 100}),
    ]


@pytest.mark.parametrize(
    ("call", "request_line", "answer", "reason"),
    [
        (
            lambda client: client.query(
                {"kind": "HogQLQuery", "query": "select evnt from events limit 10"}
            ),
            f"POST {API}/query/",
            httpx.Response(
                400,
                json={
                    "type": "validation_error",
                    "code": "invalid_input",
                    "detail": "Unable to resolve field: evnt",
                    "attr": None,
                },
            ),
            "HTTP 400: invalid_input: Unable to resolve field: evnt",
        ),
        (
            lambda client: client.get_query_status(QUERY_ID),
            f"GET {API}/query/{QUERY_ID}/",
            httpx.Response(
                400,
                json={
                    "query_status": {
                        "id": QUERY_ID,
                        "team_id": 12345,
                        "complete": True,
                        "error": True,
                        "error_message": "Query exceeds memory limits. Try reducing its scope.",
                    },
                },
            ),
            "HTTP 400: Query exceeds memory limits. Try reducing its scope.",
        ),
        (
            lambda client: client.query(HOGQL),
            f"POST {API}/query/",
            httpx.Response(
                429,
                headers={"Retry-After": "120"},
                json={
                    "type": "throttled_error",
                    "code": "api_queries_budget_exceeded",
                    "detail": "This project used its hourly budget of data read by API queries.",
                    "attr": None,
                },
            ),
            "HTTP 429: api_queries_budget_exceeded: This project used its hourly budget of data "
            "read by API queries.",
        ),
        (
            lambda client: client.get_project(),
            f"GET {API}/",
            httpx.Response(502, text="<html>Bad gateway</html>"),
            "HTTP 502: Bad Gateway",
        ),
    ],
    ids=["invalid query", "failed asynchronous query", "read budget spent", "answer with no json"],
)
async def test_a_refused_call_raises_the_error_of_posthog(
    posthog, client, posthog_api, call, request_line, answer, reason
):
    posthog_api.answers = [answer]

    with pytest.raises(posthog.PosthogError) as raised:
        await call(client)

    assert str(raised.value) == f"PostHog answered {request_line} with {reason}"


def test_a_step_of_an_app_file_takes_the_key_of_posthog(posthog, tmp_path):
    app_file = tmp_path / "metrics.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
