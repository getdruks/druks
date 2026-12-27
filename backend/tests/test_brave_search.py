import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError, ServiceStoppedError

SEARCH = "https://api.search.brave.com/res/v1/web/search"
KEY = "secret-brave-search-key"
RESULT = {
    "type": "search_result",
    "title": "Durable agents",
    "url": "https://example.com/durable-agents",
    "description": "A <strong>durable agent</strong> resumes from its last checkpoint.",
    "extra_snippets": ["Each step of the agent is a checkpoint."],
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: research
workflows:
  - name: search_web
    runs: {onDemand: true}
    steps:
      - name: search
        run: |
          curl -s "https://api.search.brave.com/res/v1/web/search?q=durable+agents&count=5" \\
            -H "X-Subscription-Token: $BRAVE_SEARCH_API_KEY"
        secrets: [brave_search.api_key]
"""


def refused(status: int, code: str, detail: str | None) -> httpx.Response:
    """Brave Search's error JSON."""
    error = {"id": "5d832250-9396-4f6e-b84a-2a1fe524cd7d", "status": status, "code": code}
    return httpx.Response(
        status,
        json={"type": "ErrorResponse", "error": {**error, "detail": detail}, "time": 1663072993},
    )


@pytest.fixture
def brave_search(declared_services):
    # No app of the suite uses Brave Search, so only the tests that need it declare it.
    module = import_module("druks.services.brave_search")
    service_registry.register(module.BraveSearch)
    return module


@pytest.fixture
def brave_search_api(monkeypatch):
    """Brave Search: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(brave_search, monkeypatch):
    card = SimpleNamespace(identity={}, secrets={"api_key": KEY})
    monkeypatch.setattr(brave_search.BraveSearch, "get", AsyncMock(return_value=card))
    return await brave_search.BraveSearch.get_client()


async def test_the_card_checks_the_key_with_a_search_for_one_result(brave_search, brave_search_api):
    found = {"type": "search", "query": {"original": "Brave Search"}, "web": {"results": []}}
    brave_search_api.answers = [httpx.Response(200, json=found)]
    settings = brave_search.BraveSearch.settings_model(api_key=KEY)

    assert await brave_search.BraveSearch.verify(settings) == {}

    [request] = brave_search_api.requests
    assert (request.method, request.url) == (
        "GET",
        httpx.URL(SEARCH, params={"count": 1, "q": "Brave Search"}),
    )
    assert request.headers["X-Subscription-Token"] == KEY


async def test_the_card_refuses_a_key_that_brave_search_does_not_accept(
    brave_search, brave_search_api
):
    brave_search_api.answers = [
        refused(422, "SUBSCRIPTION_TOKEN_INVALID", "The provided API key is invalid.")
    ]

    with pytest.raises(ServiceStoppedError) as raised:
        await brave_search.BraveSearch.verify(brave_search.BraveSearch.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Brave Search answered GET {SEARCH} with HTTP 422: SUBSCRIPTION_TOKEN_INVALID: "
        "The provided API key is invalid."
    )


async def test_the_card_refuses_a_key_when_brave_search_gives_no_answer(
    brave_search, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await brave_search.BraveSearch.verify(brave_search.BraveSearch.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Brave Search. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_a_search_sends_brave_search_its_query_parameters_with_the_api_key(
    client, brave_search_api
):
    params = {
        "count": 5,
        "offset": 1,
        "country": "DE",
        "search_lang": "de",
        "ui_lang": "de-DE",
        "safesearch": "strict",
        "freshness": "2026-11-01to2026-12-01",
        "result_filter": "web,news",
    }
    found = {
        "type": "search",
        "query": {"original": "durable agents", "more_results_available": True},
        "web": {"type": "search", "results": [RESULT]},
        "news": {"type": "news", "results": []},
    }
    nothing = {
        "type": "search",
        "query": {"original": "durable agents in 1850", "more_results_available": False},
    }
    brave_search_api.answers = [httpx.Response(200, json=found), httpx.Response(200, json=nothing)]

    assert await client.search("durable agents", params) == found
    assert await client.search("durable agents in 1850") == nothing

    assert [(request.method, request.url) for request in brave_search_api.requests] == [
        ("GET", httpx.URL(SEARCH, params={**params, "q": "durable agents"})),
        ("GET", httpx.URL(SEARCH, params={"q": "durable agents in 1850"})),
    ]
    assert {request.headers["X-Subscription-Token"] for request in brave_search_api.requests} == {
        KEY
    }


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(429, "RATE_LIMITED", "Request rate limit exceeded for plan."),
            "HTTP 429: RATE_LIMITED: Request rate limit exceeded for plan.",
        ),
        (refused(404, "SUBSCRIPTION_NOT_FOUND", None), "HTTP 404: SUBSCRIPTION_NOT_FOUND"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["rate limit", "error with no detail", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_brave_search(
    brave_search, client, brave_search_api, answer, reason
):
    brave_search_api.answers = [answer]

    with pytest.raises(brave_search.BraveSearchError) as raised:
        await client.search("durable agents", {"count": 5})

    assert str(raised.value) == f"Brave Search answered GET {SEARCH} with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_brave_search(brave_search, tmp_path):
    app_file = tmp_path / "research.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
