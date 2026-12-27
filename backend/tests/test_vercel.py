import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError, ServiceStoppedError

API = "https://api.vercel.com"
TOKEN = "secret-vercel-token"
TEAM_ID = "team_1a2b3c4d5e6f7g8h9i0j1k2l"
PROJECT_ID = "prj_7Tfc3PbVyGEsHuWAzLqd2rFJ6k9X"
DEPLOYMENT_ID = "dpl_89qyp1cskzkLrVicDaZoDbjyHuDJ"
PROJECT = {"id": PROJECT_ID, "name": "docs"}
DEPLOYMENT = {
    "id": DEPLOYMENT_ID,
    "name": "docs",
    "projectId": PROJECT_ID,
    "readyState": "BUILDING",
    "target": None,
    "url": "docs-3ij3cxz9qr.vercel.app",
}
GIT_SOURCE = {
    "type": "github",
    "repoId": "123456789",
    "ref": "feature/login",
    "sha": "dc36199b2234c6586ebe05ec94078a895c707e29",
}
RATE_LIMITED = {
    "error": {
        "code": "rate_limited",
        "message": "The rate limit of 100 exceeded. Try again in 1 hour",
        "limit": {"remaining": 0, "reset": 1571432075, "resetMs": 1571432075563, "total": 100},
    },
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: previews
workflows:
  - name: list_deployments
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://api.vercel.com/v7/deployments?projectId=docs" \\
            -H "Authorization: Bearer $VERCEL_API_KEY"
        secrets: [vercel.api_key]
"""


def listed(key: str, *items, next_page=None) -> httpx.Response:
    """One page of a list of Vercel, with its items under ``key``. ``next`` is null on the last
    page."""
    pagination = {"count": len(items), "next": next_page, "prev": None}
    return httpx.Response(200, json={key: list(items), "pagination": pagination})


@pytest.fixture
def vercel(declared_services):
    # No app of the suite uses Vercel, so only the tests that need it declare it.
    module = import_module("druks.services.vercel")
    service_registry.register(module.Vercel)
    return module


@pytest.fixture
def vercel_api(monkeypatch):
    """Vercel: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(vercel):
    return vercel.Vercel.settings_model(team_id=TEAM_ID, api_key=TOKEN)


@pytest.fixture
async def client(vercel, monkeypatch):
    card = SimpleNamespace(
        identity={"team_id": TEAM_ID, "team_slug": "acme"}, secrets={"api_key": TOKEN}
    )
    monkeypatch.setattr(vercel.Vercel, "get", AsyncMock(return_value=card))
    return await vercel.Vercel.get_client()


async def test_the_card_names_the_team_that_the_token_reaches(vercel, settings, vercel_api):
    team = {"id": TEAM_ID, "slug": "acme", "name": "Acme"}
    vercel_api.answers = [httpx.Response(200, json=team)]

    assert await vercel.Vercel.verify(settings) == {"team_slug": "acme"}

    [request] = vercel_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/v2/teams/{TEAM_ID}"))
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_card_refuses_a_token_whose_scope_does_not_reach_the_team(
    vercel, settings, vercel_api
):
    refused = {"error": {"code": "forbidden", "message": "Not authorized"}}
    vercel_api.answers = [httpx.Response(403, json=refused)]

    with pytest.raises(ServiceStoppedError) as raised:
        await vercel.Vercel.verify(settings)

    assert str(raised.value) == (
        f"Vercel answered GET {API}/v2/teams/{TEAM_ID} with HTTP 403: forbidden: Not authorized"
    )


async def test_the_card_refuses_a_token_when_vercel_gives_no_answer(
    vercel, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await vercel.Vercel.verify(settings)

    assert str(raised.value) == "Druks could not reach Vercel. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_vercel_its_json_with_the_token_and_the_team(client, vercel_api):
    repository = {"type": "github", "repoId": 123456789, "org": "acme", "repo": "docs"}
    variable = {"key": "DATABASE_URL", "value": "postgres://docs:hunter2@db", "type": "plain"}
    failed = {**DEPLOYMENT, "readyState": "ERROR", "errorCode": "BUILD_FAILED"}
    events = [{"type": "stderr", "created": 1609492210000, "payload": {"text": "Build failed"}}]
    meta = {"druksRun": "run-1"}
    canceled = {**DEPLOYMENT, "readyState": "CANCELED"}
    vercel_api.answers = [
        listed(
            "projects",
            {
                **PROJECT,
                "env": [variable],
                "link": {**repository, "deployHooks": [{"url": "https://example.com/private"}]},
                "protectionBypass": {"private": {"scope": "automation-bypass"}},
            },
        ),
        listed("deployments", DEPLOYMENT),
        httpx.Response(200, json=failed),
        httpx.Response(200, json=events),
        httpx.Response(200, json=DEPLOYMENT),
        httpx.Response(200, json=canceled),
    ]

    assert await client.list_projects({"search": "docs"}) == [{**PROJECT, "link": repository}]
    assert await client.list_deployments(PROJECT_ID, {"meta-druksRun": "run-1"}) == [DEPLOYMENT]
    assert await client.get_deployment(DEPLOYMENT_ID) == failed
    # An id from outside, such as the text of a form, stays in its own segment of the path.
    assert await client.list_deployment_events("dpl_1/../projects") == events
    assert await client.create_preview_deployment(PROJECT_ID, GIT_SOURCE, meta=meta) == DEPLOYMENT
    assert await client.cancel_deployment(DEPLOYMENT_ID) == canceled

    team = {"teamId": TEAM_ID}
    assert [(request.method, request.url) for request in vercel_api.requests] == [
        ("GET", httpx.URL(f"{API}/v10/projects", params={"search": "docs", **team})),
        (
            "GET",
            httpx.URL(
                f"{API}/v7/deployments",
                params={"meta-druksRun": "run-1", "projectId": PROJECT_ID, **team},
            ),
        ),
        ("GET", httpx.URL(f"{API}/v13/deployments/{DEPLOYMENT_ID}", params=team)),
        (
            "GET",
            httpx.URL(
                f"{API}/v3/deployments/dpl_1%2F..%2Fprojects/events",
                params={"limit": -1, **team},
            ),
        ),
        ("POST", httpx.URL(f"{API}/v13/deployments", params=team)),
        ("PATCH", httpx.URL(f"{API}/v12/deployments/{DEPLOYMENT_ID}/cancel", params=team)),
    ]
    assert {request.headers["Authorization"] for request in vercel_api.requests} == {
        f"Bearer {TOKEN}"
    }
    created = vercel_api.requests[4]
    assert json.loads(created.content) == {
        "name": PROJECT_ID,
        "project": PROJECT_ID,
        "gitSource": GIT_SOURCE,
        "meta": meta,
    }


@pytest.mark.parametrize(
    ("next_page", "cursor"),
    [("JBSWY3DPEHPK3PXP", "from"), (1540095775951, "until")],
    ids=["continuation token", "timestamp"],
)
async def test_a_list_asks_for_each_next_page_until_vercel_gives_none(
    client, vercel_api, next_page, cursor
):
    blog = {**PROJECT, "id": "prj_QmXGbK9yW2nVjT4cLpRd8sFh3aZe", "name": "blog"}
    vercel_api.answers = [
        listed("projects", PROJECT, next_page=next_page),
        listed("projects", blog),
    ]

    assert await client.list_projects() == [PROJECT, blog]

    assert [request.url for request in vercel_api.requests] == [
        httpx.URL(f"{API}/v10/projects", params={"teamId": TEAM_ID}),
        httpx.URL(f"{API}/v10/projects", params={"teamId": TEAM_ID, cursor: next_page}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(429, json=RATE_LIMITED),
            "HTTP 429: rate_limited: The rate limit of 100 exceeded. Try again in 1 hour",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["rate limit", "answer with no json"],
)
async def test_a_refused_call_raises_the_error_of_vercel(
    vercel, client, vercel_api, answer, reason
):
    vercel_api.answers = [answer]

    with pytest.raises(vercel.VercelError) as raised:
        await client.create_preview_deployment(PROJECT_ID, GIT_SOURCE)

    assert str(raised.value) == f"Vercel answered POST {API}/v13/deployments with {reason}"


def test_a_step_of_an_app_file_takes_the_token_of_vercel(vercel, tmp_path):
    app_file = tmp_path / "previews.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
