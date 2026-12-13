import logging
from importlib import import_module
from itertools import islice
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.hunter.io/v2"
SEARCH = f"{API}/domain-search"
KEY = "secret-hunter-api-key"
NAME = {"first_name": "Ana", "last_name": "Silva"}
SOURCE = {
    "domain": "blog.acme.example",
    "uri": "https://blog.acme.example/team",
    "extracted_on": "2026-03-02",
    "last_seen_on": "2026-11-20",
    "still_on_page": True,
}
DOMAIN = {
    "domain": "acme.example",
    "disposable": False,
    "webmail": False,
    "accept_all": True,
    "pattern": "{first}",
    "organization": "Acme",
    "linked_domains": [],
}
ANA = {
    "value": "ana@acme.example",
    "type": "personal",
    "provenance": "found",
    "confidence": 92,
    "sources": [SOURCE],
    "first_name": "Ana",
    "last_name": "Silva",
    "position": "Head of Sales",
    "seniority": "executive",
    "department": "sales",
    "verification": {"date": "2026-11-21", "status": "accept_all"},
}
USAGE_LIMIT = "You have reached your usage limit. Upgrade your plan if necessary."
APP_FILE = """
apiVersion: druks/v1
kind: App
name: prospects
workflows:
  - name: verify_email
    runs: {onDemand: true}
    steps:
      - name: verify
        run: |
          curl -s "https://api.hunter.io/v2/email-verifier?email=ana%40acme.example" \\
            -H "X-API-KEY: $HUNTER_API_KEY"
        secrets: [hunter.api_key]
"""


def searched(*emails) -> httpx.Response:
    """One page of Hunter's answer to a Domain Search of acme.example."""
    return httpx.Response(200, json={"data": {**DOMAIN, "emails": list(emails)}, "meta": {}})


def refused(status: int, error_id: str, details: str) -> httpx.Response:
    """Hunter's error JSON."""
    return httpx.Response(
        status, json={"errors": [{"id": error_id, "code": status, "details": details}]}
    )


@pytest.fixture
def hunter(declared_services):
    # No app of the suite uses Hunter, so only the tests that need it declare it.
    module = import_module("druks.services.hunter")
    service_registry.register(module.Hunter)
    return module


@pytest.fixture
def hunter_api(monkeypatch):
    """Hunter: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(hunter, monkeypatch):
    card = SimpleNamespace(
        identity={"email": "ops@acme.example", "plan_name": "Growth"}, secrets={"api_key": KEY}
    )
    monkeypatch.setattr(hunter.Hunter, "get", AsyncMock(return_value=card))
    return await hunter.Hunter.get_client()


async def test_the_card_names_the_user_of_the_api_key_and_the_plan(hunter, hunter_api):
    account = {
        "first_name": "Ana",
        "last_name": "Silva",
        "email": "ops@acme.example",
        "plan_name": "Growth",
        "plan_level": 2,
        "reset_date": "2027-01-11",
        "team_id": 1,
        "requests": {
            "credits": {"used": 550.0, "available": 10000.0, "remaining": 9450.0},
            "searches": {"used": 550, "available": 10000, "remaining": 9450},
            "verifications": {"used": 1100, "available": 20000, "remaining": 18900},
        },
    }
    hunter_api.answers = [httpx.Response(200, json={"data": account})]

    assert await hunter.Hunter.verify(hunter.Hunter.settings_model(api_key=KEY)) == {
        "email": "ops@acme.example",
        "plan_name": "Growth",
    }

    [request] = hunter_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/account"))
    assert request.headers["X-API-KEY"] == KEY


async def test_the_card_refuses_a_key_that_hunter_does_not_accept(hunter, hunter_api):
    hunter_api.answers = [
        refused(401, "authentication_failed", "No user found for the API key supplied")
    ]

    with pytest.raises(ServiceConnectError) as raised:
        await hunter.Hunter.verify(hunter.Hunter.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Hunter answered GET {API}/account with HTTP 401: "
        "authentication_failed: No user found for the API key supplied"
    )


async def test_the_card_refuses_a_key_when_hunter_gives_no_answer(hunter, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await hunter.Hunter.verify(hunter.Hunter.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Hunter. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_hunter_its_parameters_with_the_api_key(client, hunter_api):
    found = {
        **NAME,
        "email": "ana@acme.example",
        "score": 87,
        "domain": "acme.example",
        "accept_all": True,
        "position": "Head of Sales",
        "company": "Acme",
        "provenance": "inferred",
        "sources": [SOURCE],
        "verification": {"date": "2026-11-21", "status": "accept_all"},
    }
    checked = {
        "status": "accept_all",
        "score": 73,
        "email": "ana@acme.example",
        "regexp": True,
        "gibberish": False,
        "disposable": False,
        "webmail": False,
        "mx_records": True,
        "smtp_server": True,
        "smtp_check": False,
        "accept_all": True,
        "block": False,
        "verification": {"date": "2026-12-13", "status": "accept_all"},
        "sources": [SOURCE],
    }
    hunter_api.answers = [
        searched(ANA),
        httpx.Response(200, json={"data": found, "meta": {"params": NAME}}),
        httpx.Response(200, json={"data": checked, "meta": {"params": {"email": found["email"]}}}),
    ]

    domain = await client.search_domain("acme.example", {"seniority": "executive"}, max_results=5)
    assert domain == {**DOMAIN, "emails": [ANA]}
    assert await client.find_email("acme.example", NAME) == found
    assert await client.verify_email("ana@acme.example") == checked

    assert [request.url for request in hunter_api.requests] == [
        httpx.URL(SEARCH, params={"seniority": "executive", "domain": "acme.example", "limit": 5}),
        httpx.URL(f"{API}/email-finder", params={**NAME, "domain": "acme.example"}),
        httpx.URL(f"{API}/email-verifier", params={"email": "ana@acme.example"}),
    ]
    assert {(request.method, request.headers["X-API-KEY"]) for request in hunter_api.requests} == {
        ("GET", KEY)
    }


@pytest.mark.parametrize(
    ("max_results", "pages", "asked"),
    [
        (200, [100, 100], [{"limit": 100}, {"limit": 100, "offset": 100}]),
        (
            250,
            [100, 100, 50],
            [{"limit": 100}, {"limit": 100, "offset": 100}, {"limit": 50, "offset": 200}],
        ),
        (250, [100, 30], [{"limit": 100}, {"limit": 100, "offset": 100}]),
        (250, [0], [{"limit": 100}]),
    ],
    ids=["full pages", "last page", "short page", "no match"],
)
async def test_a_domain_search_reads_pages_until_it_holds_max_results_or_hunter_has_no_more(
    client, hunter_api, max_results, pages, asked
):
    emails = [{**ANA, "value": f"person{number}@acme.example"} for number in range(sum(pages))]
    unread = iter(emails)
    hunter_api.answers = [searched(*islice(unread, size)) for size in pages]

    assert await client.search_domain("acme.example", max_results=max_results) == {
        **DOMAIN,
        "emails": emails,
    }

    assert [request.url for request in hunter_api.requests] == [
        httpx.URL(SEARCH, params={"domain": "acme.example", **query}) for query in asked
    ]


async def test_a_domain_search_continues_from_the_requested_offset(client, hunter_api):
    emails = [{**ANA, "value": f"person{number}@acme.example"} for number in range(100, 250)]
    hunter_api.answers = [searched(*emails[:100]), searched(*emails[100:])]

    found = await client.search_domain("acme.example", {"offset": 100}, max_results=150)

    assert found["emails"] == emails
    assert [dict(request.url.params) for request in hunter_api.requests] == [
        {"domain": "acme.example", "offset": "100", "limit": "100"},
        {"domain": "acme.example", "offset": "200", "limit": "50"},
    ]


async def test_a_verification_that_hunter_has_not_finished_raises_its_status(
    hunter, client, hunter_api
):
    pending = {"params": {"email": "ana@acme.example"}, "message": "The check is in progress."}
    hunter_api.answers = [httpx.Response(202, json={"data": {}, "meta": pending})]

    with pytest.raises(hunter.HunterError) as raised:
        await client.verify_email("ana@acme.example")

    assert str(raised.value) == (
        f"Hunter answered GET {API}/email-verifier with HTTP 202 and no result. "
        "Verify the address again later."
    )
    assert (raised.value.status_code, raised.value.id) == (202, "")


@pytest.mark.parametrize(
    ("answer", "error_id", "reason"),
    [
        (
            refused(400, "invalid_domain", "The domain name is invalid"),
            "invalid_domain",
            "invalid_domain: The domain name is invalid",
        ),
        (
            refused(429, "too_many_requests", USAGE_LIMIT),
            "too_many_requests",
            f"too_many_requests: {USAGE_LIMIT}",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "", "Bad Gateway"),
    ],
    ids=["invalid domain", "spent credits", "answer with no json"],
)
async def test_a_refused_call_raises_the_status_and_the_error_id_of_hunter(
    hunter, client, hunter_api, answer, error_id, reason
):
    hunter_api.answers = [answer]

    with pytest.raises(hunter.HunterError) as raised:
        await client.find_email("acme.example", NAME)

    assert str(raised.value) == (
        f"Hunter answered GET {API}/email-finder with HTTP {answer.status_code}: {reason}"
    )
    assert (raised.value.status_code, raised.value.id) == (answer.status_code, error_id)


def test_a_step_of_an_app_file_takes_the_api_key_of_hunter(hunter, tmp_path):
    app_file = tmp_path / "prospects.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
