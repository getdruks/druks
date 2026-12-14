import asyncio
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

API = "https://api.browserbase.com/v1"
KEY = "bb_live_secret-browserbase-key"
PROJECT_ID = "4c6e8a0b-1d3f-4a5c-8e7b-9f0a1b2c3d4e"
SESSION_ID = "8f3a5c1e-2b7d-4e9a-a6c4-1d2e3f4a5b6c"
CONTEXT_ID = "c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f"
SESSION = {
    "id": SESSION_ID,
    "createdAt": "2026-12-14T09:00:00.000Z",
    "updatedAt": "2026-12-14T09:00:00.000Z",
    "projectId": PROJECT_ID,
    "startedAt": "2026-12-14T09:00:00.000Z",
    "expiresAt": "2026-12-14T09:05:00.000Z",
    "status": "RUNNING",
    "proxyBytes": 0,
    "keepAlive": False,
    "contextId": CONTEXT_ID,
    "region": "us-west-2",
}
CONNECT_URL = "wss://connect.browserbase.com/?signingKey=secret-signing-key"
# The fields of Browserbase's answer that drive the browser of the session.
CONNECT = {
    "connectUrl": CONNECT_URL,
    "seleniumRemoteUrl": "https://connect.browserbase.com/webdriver",
    "signingKey": "secret-signing-key",
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: browsing
workflows:
  - name: list_sessions
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://api.browserbase.com/v1/sessions?status=RUNNING" \\
            -H "x-bb-api-key: $BROWSERBASE_API_KEY"
        secrets: [browserbase.api_key]
"""


@pytest.fixture
def browserbase(declared_services):
    # No app of the suite uses Browserbase, so only the tests that need it declare it.
    module = import_module("druks.services.browserbase")
    service_registry.register(module.Browserbase)
    return module


@pytest.fixture
def browserbase_api(monkeypatch):
    """Browserbase: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(browserbase, monkeypatch):
    card = SimpleNamespace(identity={"project_name": "druks-smoke"}, secrets={"api_key": KEY})
    monkeypatch.setattr(browserbase.Browserbase, "get", AsyncMock(return_value=card))
    return await browserbase.Browserbase.get_client()


async def test_the_card_names_the_project_of_the_key(browserbase, browserbase_api):
    project = {
        "id": PROJECT_ID,
        "createdAt": "2026-12-01T09:00:00.000Z",
        "updatedAt": "2026-12-01T09:00:00.000Z",
        "name": "druks-smoke",
        "ownerId": "0e1f2a3b-4c5d-4e6f-8a9b-0c1d2e3f4a5b",
        "defaultTimeout": 300,
        "concurrency": 3,
    }
    browserbase_api.answers = [httpx.Response(200, json=[project])]
    settings = browserbase.Browserbase.settings_model(api_key=KEY)

    assert await browserbase.Browserbase.verify(settings) == {"project_name": "druks-smoke"}

    [request] = browserbase_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/projects"))
    assert request.headers["x-bb-api-key"] == KEY


async def test_the_card_refuses_a_key_that_browserbase_does_not_accept(
    browserbase, browserbase_api
):
    browserbase_api.answers = [httpx.Response(401, content=b'{"error":"Unauthorized"}')]

    with pytest.raises(ServiceConnectError) as raised:
        await browserbase.Browserbase.verify(browserbase.Browserbase.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f'Browserbase answered GET {API}/projects with HTTP 401: {{"error":"Unauthorized"}}'
    )


async def test_the_card_refuses_a_key_when_browserbase_gives_no_answer(
    browserbase, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await browserbase.Browserbase.verify(browserbase.Browserbase.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Browserbase. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_browserbase_its_json_with_the_key(client, browserbase_api):
    context = {
        "id": CONTEXT_ID,
        "publicKey": "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA",
        "cipherAlgorithm": "AES-256-CBC",
        "initializationVectorSize": 16,
    }
    released = {**SESSION, "status": "COMPLETED", "endedAt": "2026-12-14T09:01:00.000Z"}
    browserbase_api.answers = [
        httpx.Response(201, json=context),
        httpx.Response(201, json={**SESSION, **CONNECT}),
        httpx.Response(200, json={**SESSION, **CONNECT}),
        httpx.Response(200, json={**SESSION, **CONNECT}),
        httpx.Response(200, json={**released, **CONNECT}),
    ]
    options = {"browserSettings": {"context": {"id": CONTEXT_ID, "persist": True}}}

    assert await client.create_context({"name": "druks-smoke"}) == context
    assert await client.create_session(options, timeout=300) == SESSION
    assert await client.get_session(SESSION_ID) == SESSION
    assert await client.get_connect_url(SESSION_ID) == CONNECT_URL
    assert await client.release_session(SESSION_ID) == released

    session_url = httpx.URL(f"{API}/sessions/{SESSION_ID}")
    assert [(request.method, request.url) for request in browserbase_api.requests] == [
        ("POST", httpx.URL(f"{API}/contexts")),
        ("POST", httpx.URL(f"{API}/sessions")),
        ("GET", session_url),
        ("GET", session_url),
        ("POST", session_url),
    ]
    assert {request.headers["x-bb-api-key"] for request in browserbase_api.requests} == {KEY}
    written = [browserbase_api.requests[index] for index in (0, 1, 4)]
    assert [json.loads(request.content) for request in written] == [
        {"name": "druks-smoke"},
        {**options, "timeout": 300},
        {"status": "REQUEST_RELEASE"},
    ]


async def test_a_session_releases_the_browser_when_the_work_ends(client, browserbase_api):
    browserbase_api.answers = [
        httpx.Response(201, json={**SESSION, **CONNECT}),
        httpx.Response(200, json={**SESSION, "status": "COMPLETED"}),
    ]

    async with client.session({"keepAlive": True}, timeout=120) as session:
        assert session == SESSION
        assert len(browserbase_api.requests) == 1

    create, release = browserbase_api.requests
    assert json.loads(create.content) == {"keepAlive": True, "timeout": 120}
    assert release.url == f"{API}/sessions/{SESSION_ID}"
    assert json.loads(release.content) == {"status": "REQUEST_RELEASE"}


async def test_a_failed_url_lookup_releases_the_browser(browserbase, client, browserbase_api):
    browserbase_api.answers = [
        httpx.Response(201, json=SESSION),
        httpx.Response(503),
        httpx.Response(400),
    ]

    with pytest.raises(browserbase.BrowserbaseError, match="HTTP 503"):
        async with client.session(timeout=120) as session:
            await client.get_connect_url(session["id"])

    _, _, release = browserbase_api.requests
    assert json.loads(release.content) == {"status": "REQUEST_RELEASE"}


@pytest.mark.parametrize("failure", [ConnectionError, asyncio.CancelledError])
async def test_a_failed_connection_releases_the_browser(client, browserbase_api, failure):
    browserbase_api.answers = [
        httpx.Response(201, json=SESSION),
        httpx.Response(200, json={**SESSION, **CONNECT}),
        httpx.Response(503),
    ]
    connect_over_cdp = AsyncMock(side_effect=failure)

    with pytest.raises(failure):
        async with client.session(timeout=120) as session:
            await connect_over_cdp(await client.get_connect_url(session["id"]))

    _, _, release = browserbase_api.requests
    assert json.loads(release.content) == {"status": "REQUEST_RELEASE"}


async def test_a_failed_release_after_success_raises(browserbase, client, browserbase_api):
    browserbase_api.answers = [httpx.Response(201, json=SESSION), httpx.Response(503)]

    with pytest.raises(browserbase.BrowserbaseError, match="HTTP 503"):
        async with client.session(timeout=120) as session:
            assert session == SESSION


async def test_a_session_that_ended_gives_no_connect_url(browserbase, client, browserbase_api):
    ended = {**SESSION, "status": "TIMED_OUT", "endedAt": "2026-12-14T09:05:00.000Z", **CONNECT}
    browserbase_api.answers = [httpx.Response(200, json=ended)]

    with pytest.raises(browserbase.BrowserbaseError) as raised:
        await client.get_connect_url(SESSION_ID)

    assert str(raised.value) == (
        f"The Browserbase session {SESSION_ID} ended with the status TIMED_OUT. "
        "Create a new session."
    )


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(429, content=b'{"error":"Too Many Requests"}'),
            'HTTP 429: {"error":"Too Many Requests"}',
        ),
        (httpx.Response(502), "HTTP 502: Bad Gateway"),
    ],
    ids=["limit of the plan", "no body"],
)
async def test_a_refused_call_raises_the_answer_of_browserbase(
    browserbase, client, browserbase_api, answer, reason
):
    browserbase_api.answers = [answer]

    with pytest.raises(browserbase.BrowserbaseError) as raised:
        await client.create_session(timeout=300)

    assert str(raised.value) == f"Browserbase answered POST {API}/sessions with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_browserbase(browserbase, tmp_path):
    app_file = tmp_path / "browsing.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
