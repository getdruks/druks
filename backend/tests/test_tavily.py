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

API = "https://api.tavily.com"
KEY = "tvly-secret-tavily-key"
RESULT = {
    "url": "https://example.com/durable-agents",
    "title": "Durable agents",
    "content": "A durable agent resumes from its last checkpoint.",
    "score": 0.81,
}
USAGE_LIMIT = (
    "This request exceeds your plan's set usage limit. Please upgrade your plan or contact "
    "support@tavily.com"
)
VALIDATION_ERROR = (
    '{"detail":[{"type":"string_type","loc":["body","query"],'
    '"msg":"Input should be a valid string","input":[]}]}'
)
APP_FILE = """
apiVersion: druks/v1
kind: App
name: web
workflows:
  - name: search_web
    runs: {onDemand: true}
    steps:
      - name: search
        run: |
          curl -s -X POST https://api.tavily.com/search \\
            -H "Authorization: Bearer $TAVILY_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"query": "durable agents", "max_results": 5, "search_depth": "basic"}'
        secrets: [tavily.api_key]
"""


def refused(status: int, message: str) -> httpx.Response:
    """Tavily's error JSON."""
    return httpx.Response(status, json={"detail": {"error": message}})


@pytest.fixture
def tavily(declared_services):
    # No app of the suite uses Tavily, so only the tests that need it declare it.
    module = import_module("druks.services.tavily")
    service_registry.register(module.Tavily)
    return module


@pytest.fixture
def tavily_api(monkeypatch):
    """Tavily: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(tavily, monkeypatch):
    card = SimpleNamespace(identity={"plan": "Bootstrap"}, secrets={"api_key": KEY})
    monkeypatch.setattr(tavily.Tavily, "get", AsyncMock(return_value=card))
    return await tavily.Tavily.get_client()


async def test_the_card_names_the_plan_of_the_account_of_the_api_key(tavily, tavily_api):
    usage = {
        "key": {"usage": 150, "limit": 1000, "search_usage": 100, "extract_usage": 25},
        "account": {
            "current_plan": "Bootstrap",
            "plan_usage": 500,
            "plan_limit": 15000,
            "paygo_usage": 25,
            "paygo_limit": 100,
        },
    }
    tavily_api.answers = [httpx.Response(200, json=usage)]

    assert await tavily.Tavily.verify(tavily.Tavily.settings_model(api_key=KEY)) == {
        "plan": "Bootstrap"
    }

    [request] = tavily_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/usage")
    assert request.headers["Authorization"] == f"Bearer {KEY}"


async def test_the_card_refuses_a_key_that_tavily_does_not_accept(tavily, tavily_api):
    tavily_api.answers = [refused(401, "Unauthorized: missing or invalid API key.")]

    with pytest.raises(ServiceConnectError) as raised:
        await tavily.Tavily.verify(tavily.Tavily.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Tavily answered GET {API}/usage with HTTP 401: Unauthorized: missing or invalid API key."
    )


async def test_the_card_refuses_a_key_when_tavily_gives_no_answer(tavily, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await tavily.Tavily.verify(tavily.Tavily.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Tavily. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_tavily_its_json_with_the_api_key(client, tavily_api):
    filters = {
        "include_domains": ["example.com"],
        "start_date": "2026-11-01",
        "end_date": "2026-12-01",
        "include_raw_content": "markdown",
        "auto_parameters": True,
    }
    found = {"query": "durable agents", "results": [RESULT], "images": [], "answer": None}
    nothing = {"query": "durable agents in 1850", "results": [], "images": [], "answer": None}
    urls = [RESULT["url"], "not-a-url"]
    # Tavily answers a page that it could not read in failed_results, beside the pages it read.
    read = {
        "results": [{"url": RESULT["url"], "raw_content": "# Durable agents"}],
        "failed_results": [{"url": "not-a-url", "error": "Validation Error: Invalid URL format"}],
        "response_time": 0.02,
    }
    tavily_api.answers = [
        httpx.Response(200, json=found),
        httpx.Response(200, json=nothing),
        httpx.Response(200, json=read),
    ]

    assert (
        await client.search("durable agents", filters, max_results=5, search_depth="basic") == found
    )
    assert (
        await client.search("durable agents in 1850", max_results=3, search_depth="fast") == nothing
    )
    assert await client.extract(urls, {"format": "markdown"}, extract_depth="basic") == read

    assert [(request.method, str(request.url)) for request in tavily_api.requests] == [
        ("POST", f"{API}/search"),
        ("POST", f"{API}/search"),
        ("POST", f"{API}/extract"),
    ]
    assert {request.headers["Authorization"] for request in tavily_api.requests} == {
        f"Bearer {KEY}"
    }
    assert [json.loads(request.content) for request in tavily_api.requests] == [
        {"query": "durable agents", "max_results": 5, "search_depth": "basic", **filters},
        {"query": "durable agents in 1850", "max_results": 3, "search_depth": "fast"},
        {"urls": urls, "extract_depth": "basic", "format": "markdown"},
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (refused(432, USAGE_LIMIT), f"HTTP 432: {USAGE_LIMIT}"),
        (httpx.Response(422, text=VALIDATION_ERROR), f"HTTP 422: {VALIDATION_ERROR}"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["usage limit", "invalid field", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_tavily(
    tavily, client, tavily_api, answer, reason
):
    tavily_api.answers = [answer]

    with pytest.raises(tavily.TavilyError) as raised:
        await client.search("durable agents", max_results=5, search_depth="basic")

    assert str(raised.value) == f"Tavily answered POST {API}/search with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_tavily(tavily, tmp_path):
    app_file = tmp_path / "web.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
