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

API = "https://api.exa.ai"
KEY = "secret-exa-key"
RESULT = {
    "id": "https://example.com/durable-agents",
    "url": "https://example.com/durable-agents",
    "title": "Durable agents",
    "publishedDate": "2026-11-02T00:00:00.000Z",
    "highlights": ["A durable agent resumes from its last checkpoint."],
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: research
workflows:
  - name: search_news
    runs: {onDemand: true}
    steps:
      - name: search
        run: |
          curl -s -X POST https://api.exa.ai/search \\
            -H "x-api-key: $EXA_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"query": "durable agents", "numResults": 5}'
        secrets: [exa.api_key]
"""


def refused(status: int, tag: str, message: str) -> httpx.Response:
    """Exa's error JSON."""
    return httpx.Response(status, json={"requestId": "request-1", "error": message, "tag": tag})


@pytest.fixture
def exa(declared_services):
    # No app of the suite uses Exa, so only the tests that need it declare it.
    module = import_module("druks.services.exa")
    service_registry.register(module.Exa)
    return module


@pytest.fixture
def exa_api(monkeypatch):
    """Exa: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(exa, monkeypatch):
    card = SimpleNamespace(identity={"team_name": "Acme"}, secrets={"api_key": KEY})
    monkeypatch.setattr(exa.Exa, "get", AsyncMock(return_value=card))
    return await exa.Exa.get_client()


async def test_the_card_names_the_team_of_the_api_key(exa, exa_api):
    team = {
        "object": "team",
        "id": "team-1",
        "name": "Acme",
        "concurrency": {"active": 0, "queued": 0},
        "limits": {"maxConcurrent": None, "maxQueued": None},
    }
    exa_api.answers = [httpx.Response(200, json=team)]

    assert await exa.Exa.verify(exa.Exa.settings_model(api_key=KEY)) == {"team_name": "Acme"}

    [request] = exa_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/websets/v0/teams/me")


async def test_the_card_refuses_a_key_that_exa_does_not_accept(exa, exa_api):
    exa_api.answers = [refused(401, "INVALID_API_KEY", "Invalid API key")]

    with pytest.raises(ServiceConnectError) as raised:
        await exa.Exa.verify(exa.Exa.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Exa answered GET {API}/websets/v0/teams/me with HTTP 401: INVALID_API_KEY: "
        "Invalid API key"
    )


async def test_the_card_refuses_a_key_when_exa_gives_no_answer(exa, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await exa.Exa.verify(exa.Exa.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Exa. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_exa_its_json_with_the_api_key(client, exa_api):
    filters = {
        "includeDomains": ["example.com"],
        "startPublishedDate": "2026-11-01T00:00:00.000Z",
        "contents": {"highlights": {"maxCharacters": 2000}},
    }
    contents = {
        "ids": [RESULT["id"], "https://example.com/gone"],
        "text": {"maxCharacters": 5000},
    }
    found = {"requestId": "request-1", "results": [RESULT], "costDollars": {"total": 0.007}}
    nothing = {"requestId": "request-2", "results": [], "costDollars": {"total": 0.005}}
    # Exa answers a page that it could not read in statuses, beside the pages that it read.
    read = {
        "requestId": "request-3",
        "results": [{**RESULT, "text": "A durable agent resumes from its last checkpoint."}],
        "statuses": [
            {"id": RESULT["id"], "status": "success", "source": "cached"},
            {
                "id": "https://example.com/gone",
                "status": "error",
                "error": {"tag": "CRAWL_NOT_FOUND", "httpStatusCode": 404},
            },
        ],
    }
    exa_api.answers = [
        httpx.Response(200, json=found),
        httpx.Response(200, json=nothing),
        httpx.Response(200, json=read),
    ]

    assert await client.search("durable agents", 5, filters) == found
    assert await client.search("durable agents in 1850", 3) == nothing
    assert await client.get_contents(contents) == read

    assert [(request.method, str(request.url)) for request in exa_api.requests] == [
        ("POST", f"{API}/search"),
        ("POST", f"{API}/search"),
        ("POST", f"{API}/contents"),
    ]
    assert {request.headers["x-api-key"] for request in exa_api.requests} == {KEY}
    assert [json.loads(request.content) for request in exa_api.requests] == [
        {"query": "durable agents", "numResults": 5, **filters},
        {"query": "durable agents in 1850", "numResults": 3},
        contents,
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(429, "RATE_LIMIT_EXCEEDED", "Rate limit exceeded"),
            "HTTP 429: RATE_LIMIT_EXCEEDED: Rate limit exceeded",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["rate limit", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_exa(exa, client, exa_api, answer, reason):
    exa_api.answers = [answer]

    with pytest.raises(exa.ExaError) as raised:
        await client.search("durable agents", 5)

    assert str(raised.value) == f"Exa answered POST {API}/search with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_exa(exa, tmp_path):
    app_file = tmp_path / "research.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
