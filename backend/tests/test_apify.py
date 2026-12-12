import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import ServiceConnectError

API = "https://api.apify.com"
TOKEN = "secret-apify-token"
RUN = {
    "id": "HG7ML7M8z78YcAPEB",
    "actId": "nFJndFXA5zjCTuudP",
    "status": "READY",
    "defaultDatasetId": "WkzbQMuFYuamGv3YF",
}


def refused(status: int, error_type: str, message: str) -> httpx.Response:
    """Apify's error JSON."""
    return httpx.Response(status, json={"error": {"type": error_type, "message": message}})


@pytest.fixture
def apify(declared_services):
    # No app of the suite uses Apify, so only these tests declare it.
    return import_module("druks.services.apify")


@pytest.fixture
def apify_api(monkeypatch):
    """Apify: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(apify, monkeypatch):
    card = SimpleNamespace(secrets={"api_key": TOKEN})
    monkeypatch.setattr(apify.Apify, "get", AsyncMock(return_value=card))
    return await apify.Apify.get_client()


@pytest.mark.parametrize(
    ("user", "fact"),
    [({"id": "user-1", "username": "ana"}, "ana"), ({}, "")],
    ids=["named", "no name"],
)
async def test_the_card_names_the_account_of_the_token(apify, apify_api, user, fact):
    apify_api.answers = [httpx.Response(200, json={"data": user})]
    settings = apify.Apify.settings_model(api_key=TOKEN)

    assert await apify.Apify.verify(settings) == {"username": fact}

    [request] = apify_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/v2/users/me")


async def test_the_card_refuses_a_token_that_apify_does_not_accept(apify, apify_api):
    unauthorized = refused(
        401, "user-or-token-not-found", "User was not found or authentication token is not valid"
    )
    apify_api.answers = [unauthorized]

    with pytest.raises(ServiceConnectError) as raised:
        await apify.Apify.verify(apify.Apify.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Apify answered GET {API}/v2/users/me with HTTP 401: user-or-token-not-found: User was "
        "not found or authentication token is not valid. Paste the current API token on the "
        "Apify card."
    )


async def test_the_card_refuses_a_token_when_apify_gives_no_answer(apify, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await apify.Apify.verify(apify.Apify.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Apify. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_apify_its_json_with_the_api_token(client, apify_api):
    run_input = {"startUrls": [{"url": "https://example.com"}]}
    limits = {"build": "latest", "timeout": 300, "memory": 256, "maxTotalChargeUsd": 0.5}
    page = {"offset": 100, "limit": 100}
    running = {**RUN, "status": "RUNNING"}
    aborted = {**RUN, "status": "ABORTED"}
    items = [{"url": "https://example.com", "title": "Example Domain"}]
    apify_api.answers = [
        httpx.Response(201, json={"data": RUN}),
        httpx.Response(200, json={"data": running}),
        httpx.Response(200, json={"data": aborted}),
        httpx.Response(200, json=items, headers={"X-Apify-Pagination-Total": "101"}),
    ]

    assert await client.start_run("apify/website-content-crawler", run_input, limits) == RUN
    assert await client.get_run(RUN["id"]) == running
    assert await client.abort_run(RUN["id"]) == aborted
    assert await client.list_dataset_items(RUN["defaultDatasetId"], page) == {
        "items": items,
        "total": 101,
    }

    # Apify's paths name an Actor username~actor-name, where Apify Store writes a slash.
    assert [(request.method, request.url) for request in apify_api.requests] == [
        ("POST", httpx.URL(f"{API}/v2/actors/apify~website-content-crawler/runs", params=limits)),
        ("GET", httpx.URL(f"{API}/v2/actor-runs/HG7ML7M8z78YcAPEB")),
        ("POST", httpx.URL(f"{API}/v2/actor-runs/HG7ML7M8z78YcAPEB/abort")),
        ("GET", httpx.URL(f"{API}/v2/datasets/WkzbQMuFYuamGv3YF/items", params=page)),
    ]
    assert {request.headers["Authorization"] for request in apify_api.requests} == {
        f"Bearer {TOKEN}"
    }
    started = apify_api.requests[0]
    assert started.headers["Content-Type"] == "application/json"
    assert json.loads(started.content) == run_input


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(
                402,
                "actor-memory-limit-exceeded",
                "By launching this job you will exceed the memory limit of 8192MB for all your "
                "Actor runs and builds (currently used: 8192MB, requested: 1024MB).",
            ),
            "HTTP 402: actor-memory-limit-exceeded: By launching this job you will exceed the "
            "memory limit of 8192MB for all your Actor runs and builds (currently used: 8192MB, "
            "requested: 1024MB).",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["limit of the plan", "answer with no json"],
)
async def test_a_refused_call_raises_the_type_and_the_message_of_apify(
    apify, client, apify_api, answer, reason
):
    apify_api.answers = [answer]

    with pytest.raises(apify.ApifyError) as raised:
        await client.start_run("apify~hello-world", {})

    assert str(raised.value) == (
        f"Apify answered POST {API}/v2/actors/apify~hello-world/runs with {reason}"
    )
