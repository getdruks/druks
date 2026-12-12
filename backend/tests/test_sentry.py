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

API = "https://sentry.io/api/0"
TOKEN = "secret-sentry-token"
ORGANIZATIONS = f"{API}/organizations/"
PROJECTS = f"{API}/organizations/acme/projects/"
ISSUES = f"{API}/organizations/acme/issues/"
ISSUE_URL = f"{ISSUES}42/"
SEARCH = {"project": ["4505"], "query": "is:unresolved"}
ISSUE = {
    "id": "42",
    "shortId": "WEB-1A",
    "title": "ZeroDivisionError: division by zero",
    "status": "unresolved",
    "substatus": "ongoing",
    "project": {"id": "4505", "slug": "web"},
}
# Sentry refuses a field of a write under the name of the field.
INVALID_STATUS = '{"status":["\\"closed\\" is not a valid choice."]}'
APP_FILE = """
apiVersion: druks/v1
kind: App
name: triage
workflows:
  - name: list_issues
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://sentry.io/api/0/organizations/acme/issues/?query=is%3Aunresolved" \\
            -H "Authorization: Bearer $SENTRY_API_KEY"
        secrets: [sentry.api_key]
"""


def listed(url: str, *items, next_cursor: str = "") -> httpx.Response:
    """One page of a list of Sentry. The Link header names a cursor of the previous and of
    the next page, also on the last page, and says whether each holds results."""
    cursor = next_cursor or "1735000000000:0:0"
    results = "true" if next_cursor else "false"
    link = (
        f'<{url}?&cursor=0:0:1>; rel="previous"; results="false"; cursor="0:0:1", '
        f'<{url}?&cursor={cursor}>; rel="next"; results="{results}"; cursor="{cursor}"'
    )
    return httpx.Response(200, json=list(items), headers={"Link": link})


def refused(status: int, detail: str) -> httpx.Response:
    return httpx.Response(status, json={"detail": detail})


@pytest.fixture
def sentry(declared_services):
    # No app of the suite uses Sentry, so only the tests that need it declare it.
    module = import_module("druks.services.sentry")
    service_registry.register(module.Sentry)
    return module


@pytest.fixture
def sentry_api(monkeypatch):
    """Sentry: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(sentry, monkeypatch):
    card = SimpleNamespace(identity={"organizations": "acme"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(sentry.Sentry, "get", AsyncMock(return_value=card))
    return await sentry.Sentry.get_client()


async def test_the_card_names_the_organizations_that_the_token_reaches(sentry, sentry_api):
    sentry_api.answers = [
        listed(ORGANIZATIONS, {"id": "1", "slug": "acme"}, {"id": "2", "slug": "acme-labs"})
    ]

    assert await sentry.Sentry.verify(sentry.Sentry.settings_model(api_key=TOKEN)) == {
        "organizations": "acme, acme-labs"
    }

    [request] = sentry_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(ORGANIZATIONS))


async def test_the_card_refuses_a_token_that_sentry_does_not_accept(sentry, sentry_api):
    sentry_api.answers = [refused(401, "Invalid token")]

    with pytest.raises(ServiceConnectError) as raised:
        await sentry.Sentry.verify(sentry.Sentry.settings_model(api_key=TOKEN))

    assert str(raised.value) == f"Sentry answered GET {ORGANIZATIONS} with HTTP 401: Invalid token"


async def test_the_card_refuses_a_token_when_sentry_gives_no_answer(sentry, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await sentry.Sentry.verify(sentry.Sentry.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Sentry. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_sentry_its_json_with_the_api_token(client, sentry_api):
    project = {"id": "4505", "slug": "web", "name": "Web"}
    # The recommended event of the issue, with its stack trace as Sentry gives it.
    event = {
        "eventID": "9fac2ceed9344f2bbfdd1fdacb0ed9b1",
        "groupID": "42",
        "entries": [
            {
                "type": "exception",
                "data": {
                    "values": [
                        {
                            "type": "ZeroDivisionError",
                            "stacktrace": {"frames": [{"filename": "app.py", "lineNo": 12}]},
                        }
                    ]
                },
            }
        ],
        "tags": [{"key": "environment", "value": "production"}],
    }
    resolved = {**ISSUE, "status": "resolved", "substatus": None}
    sentry_api.answers = [
        listed(PROJECTS, project),
        listed(ISSUES, ISSUE),
        httpx.Response(200, json=ISSUE),
        httpx.Response(200, json=event),
        httpx.Response(200, json=resolved),
    ]

    assert await client.list_projects("acme") == [project]
    assert await client.list_issues("acme", SEARCH) == [ISSUE]
    assert await client.get_issue("acme", "42") == ISSUE
    assert await client.get_event("acme", "42") == event
    assert await client.update_issue("acme", "42", {"status": "resolved"}) == resolved

    assert [(request.method, request.url) for request in sentry_api.requests] == [
        ("GET", httpx.URL(PROJECTS)),
        ("GET", httpx.URL(ISSUES, params=SEARCH)),
        ("GET", httpx.URL(ISSUE_URL)),
        ("GET", httpx.URL(f"{ISSUE_URL}events/recommended/")),
        ("PUT", httpx.URL(ISSUE_URL)),
    ]
    assert {request.headers["Authorization"] for request in sentry_api.requests} == {
        f"Bearer {TOKEN}"
    }
    assert json.loads(sentry_api.requests[-1].content) == {"status": "resolved"}


async def test_a_list_follows_the_cursor_of_the_next_link_until_it_holds_no_results(
    client, sentry_api
):
    older = {**ISSUE, "id": "41", "shortId": "WEB-19"}
    sentry_api.answers = [
        listed(ISSUES, ISSUE, next_cursor="1735000000000:100:0"),
        listed(ISSUES, older),
    ]

    assert await client.list_issues("acme", SEARCH) == [ISSUE, older]

    assert [request.url for request in sentry_api.requests] == [
        httpx.URL(ISSUES, params=SEARCH),
        httpx.URL(ISSUES, params={**SEARCH, "cursor": "1735000000000:100:0"}),
    ]


@pytest.mark.parametrize(
    ("call", "answer", "reason"),
    [
        (
            lambda client: client.list_issues("acme", {"project": ["4506"]}),
            refused(403, "You do not have permission to perform this action."),
            f"GET {ISSUES} with HTTP 403: You do not have permission to perform this action.",
        ),
        (
            lambda client: client.update_issue("acme", "42", {"status": "closed"}),
            httpx.Response(400, content=INVALID_STATUS.encode()),
            f"PUT {ISSUE_URL} with HTTP 400: {INVALID_STATUS}",
        ),
        (
            lambda client: client.get_issue("acme", "42"),
            httpx.Response(502, text="<html>Bad gateway</html>"),
            f"GET {ISSUE_URL} with HTTP 502: Bad Gateway",
        ),
    ],
    ids=["project out of reach", "invalid status", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_sentry(
    sentry, client, sentry_api, call, answer, reason
):
    sentry_api.answers = [answer]

    with pytest.raises(sentry.SentryError) as raised:
        await call(client)

    assert str(raised.value) == f"Sentry answered {reason}"


def test_a_step_of_an_app_file_takes_the_api_token_of_sentry(sentry, tmp_path):
    app_file = tmp_path / "triage.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
