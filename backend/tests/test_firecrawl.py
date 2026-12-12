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

API = "https://api.firecrawl.dev"
TOKEN = "fc-secret-key"
SITE = "https://example.com"
CRAWL_ID = "0198f2a4-5b1c-7d3e-9f40-1a2b3c4d5e6f"
CRAWL = f"{API}/v2/crawl/{CRAWL_ID}"
INSTALL = {"markdown": "# Install", "metadata": {"sourceURL": f"{SITE}/docs/install"}}
USAGE = {"markdown": "# Usage", "metadata": {"sourceURL": f"{SITE}/docs/usage"}}
LIMITS = {"markdown": "# Limits", "metadata": {"sourceURL": f"{SITE}/docs/limits"}}
SCHEMA_ERROR = (
    "Schema contains invalid structure for OpenAI: object type with no 'properties' defined "
    "but 'additionalProperties: true' (schema-less dictionary not supported by OpenAI). "
    "Please define specific properties for your object."
)
APP_FILE = """
apiVersion: druks/v1
kind: App
name: pages
workflows:
  - name: scrape_page
    runs: {onDemand: true}
    steps:
      - name: scrape
        run: |
          curl -s -X POST https://api.firecrawl.dev/v2/scrape \\
            -H "Authorization: Bearer $FIRECRAWL_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"url": "https://example.com/docs/install", "formats": ["markdown"]}'
        secrets: [firecrawl.api_key]
"""


def crawl_part(status: str, *pages, next_url: str = "") -> httpx.Response:
    """One answer of Firecrawl to the read of a crawl."""
    body = {"status": status, "total": 3, "completed": 3, "creditsUsed": 3, "data": list(pages)}
    if next_url:
        body["next"] = next_url
    return httpx.Response(200, json=body)


@pytest.fixture
def firecrawl(declared_services):
    # No app of the suite uses Firecrawl, so only the tests that need it declare it.
    module = import_module("druks.services.firecrawl")
    service_registry.register(module.Firecrawl)
    return module


@pytest.fixture
def firecrawl_api(monkeypatch):
    """Firecrawl: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(firecrawl, monkeypatch):
    card = SimpleNamespace(identity={}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(firecrawl.Firecrawl, "get", AsyncMock(return_value=card))
    return await firecrawl.Firecrawl.get_client()


async def test_the_card_checks_the_key_with_the_credit_usage_of_the_team(firecrawl, firecrawl_api):
    usage = {"success": True, "data": {"remainingCredits": 480, "planCredits": 500}}
    firecrawl_api.answers = [httpx.Response(200, json=usage)]

    assert await firecrawl.Firecrawl.verify(firecrawl.Firecrawl.settings_model(api_key=TOKEN)) == {}

    [request] = firecrawl_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/v2/team/credit-usage")
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_card_refuses_a_key_that_firecrawl_does_not_accept(firecrawl, firecrawl_api):
    refused = {"success": False, "error": "Unauthorized: Invalid token"}
    firecrawl_api.answers = [httpx.Response(401, json=refused)]

    with pytest.raises(ServiceConnectError) as raised:
        await firecrawl.Firecrawl.verify(firecrawl.Firecrawl.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Firecrawl answered GET {API}/v2/team/credit-usage with HTTP 401: "
        "Unauthorized: Invalid token"
    )


async def test_the_card_refuses_a_key_when_firecrawl_gives_no_answer(
    firecrawl, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await firecrawl.Firecrawl.verify(firecrawl.Firecrawl.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Firecrawl. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_firecrawl_its_json_with_the_api_key(client, firecrawl_api):
    schema = {"type": "object", "properties": {"title": {"type": "string"}}}
    formats = {"formats": ["markdown", {"type": "json", "schema": schema}]}
    crawl_options = {"includePaths": ["^/docs/.*$"], "scrapeOptions": {"formats": ["markdown"]}}
    scraped = {"success": True, "data": {**INSTALL, "json": {"title": "Install"}}}
    mapped = {"success": True, "links": [{"url": f"{SITE}/docs/install"}]}
    started = {"success": True, "id": CRAWL_ID, "url": CRAWL}
    errors = {
        "errors": [{"id": "job-1", "url": f"{SITE}/docs/old", "error": "Page returned 404"}],
        "robotsBlocked": [f"{SITE}/docs/private"],
    }
    firecrawl_api.answers = [
        httpx.Response(200, json=scraped),
        httpx.Response(200, json=mapped),
        httpx.Response(200, json=started),
        crawl_part("scraping", INSTALL, next_url=f"{CRAWL}?skip=1"),
        httpx.Response(200, json=errors),
        httpx.Response(200, json={"status": "cancelled"}),
    ]

    assert await client.scrape(f"{SITE}/docs/install", formats) == scraped
    assert await client.map_site(SITE) == mapped
    assert await client.start_crawl(SITE, crawl_options, limit=20) == started
    assert (await client.get_crawl(CRAWL_ID))["data"] == [INSTALL]
    assert await client.get_crawl_errors(CRAWL_ID) == errors
    assert await client.cancel_crawl(CRAWL_ID) == {"status": "cancelled"}

    assert [(request.method, str(request.url)) for request in firecrawl_api.requests] == [
        ("POST", f"{API}/v2/scrape"),
        ("POST", f"{API}/v2/map"),
        ("POST", f"{API}/v2/crawl"),
        ("GET", CRAWL),
        ("GET", f"{CRAWL}/errors"),
        ("DELETE", CRAWL),
    ]
    assert {request.headers["Authorization"] for request in firecrawl_api.requests} == {
        f"Bearer {TOKEN}"
    }
    scrape, map_site, crawl, *_ = firecrawl_api.requests
    assert [json.loads(request.content) for request in (scrape, map_site, crawl)] == [
        {**formats, "url": f"{SITE}/docs/install"},
        {"url": SITE},
        {**crawl_options, "url": SITE, "limit": 20},
    ]


async def test_a_crawl_id_stays_one_segment_of_the_path(client, firecrawl_api):
    firecrawl_api.answers = [httpx.Response(200, json={"status": "cancelled"})]

    await client.cancel_crawl("../team/credit-usage")

    [request] = firecrawl_api.requests
    assert request.url.raw_path == b"/v2/crawl/..%2Fteam%2Fcredit-usage"


async def test_the_pages_of_a_crawl_follow_next_on_firecrawl_until_a_part_is_empty(
    client, firecrawl_api
):
    # Firecrawl builds ``next`` from the host that it saw. The key goes to Firecrawl only.
    elsewhere = f"https://elsewhere.example/v2/crawl/{CRAWL_ID}?skip=1"
    firecrawl_api.answers = [
        crawl_part("cancelled", INSTALL, USAGE, next_url=f"{CRAWL}?skip=2"),
        crawl_part("cancelled", LIMITS),
        crawl_part("scraping", INSTALL, next_url=elsewhere),
        crawl_part("scraping", next_url=elsewhere),
    ]

    assert await client.list_crawl_pages(CRAWL_ID) == [INSTALL, USAGE, LIMITS]
    assert await client.list_crawl_pages(CRAWL_ID) == [INSTALL]

    assert [str(request.url) for request in firecrawl_api.requests] == [
        CRAWL,
        f"{CRAWL}?skip=2",
        CRAWL,
        f"{CRAWL}?skip=1",
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                400, json={"success": False, "code": "BAD_REQUEST", "error": SCHEMA_ERROR}
            ),
            f"HTTP 400: {SCHEMA_ERROR}",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["invalid schema", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_firecrawl(
    firecrawl, client, firecrawl_api, answer, reason
):
    firecrawl_api.answers = [answer]
    schemaless = {"type": "object", "additionalProperties": True}

    with pytest.raises(firecrawl.FirecrawlError) as raised:
        await client.scrape(SITE, {"formats": [{"type": "json", "schema": schemaless}]})

    assert str(raised.value) == f"Firecrawl answered POST {API}/v2/scrape with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_firecrawl(firecrawl, tmp_path):
    app_file = tmp_path / "pages.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
