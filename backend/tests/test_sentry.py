import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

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


class SentryApi(BaseHTTPRequestHandler):
    """The organizations of the server, and a search of the issues of one of them. The
    search keeps each issue whose kept first seen time is at or after the time of its query,
    newest first, in pages of ``page_size`` items."""

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        self.server.requests.append((url.path, query))
        if url.path == "/api/0/organizations/":
            items = [{"slug": slug} for slug in self.server.organizations]
        else:
            slug = url.path.removeprefix("/api/0/organizations/").removesuffix("/issues/")
            if not self.server.organizations[slug]:
                # Sentry answers an organization with no project with no Link header.
                self.send_answer(httpx.Response(200, json=[]))
                return
            since = datetime.fromisoformat(query["query"][0].removeprefix("firstSeen:>="))
            first_seen = self.server.first_seen
            found = [
                issue
                for issue in self.server.organizations[slug]
                if first_seen[issue["id"]] >= since
            ]
            items = sorted(found, key=lambda issue: first_seen[issue["id"]], reverse=True)
        start = int(query.get("cursor", ["0:0:0"])[0].split(":")[1])
        end = start + self.server.page_size
        next_cursor = ""
        if end < len(items):
            next_cursor = f"0:{end}:0"
        self.send_answer(listed(url.path, *items[start:end], next_cursor=next_cursor))

    def send_answer(self, answer: httpx.Response) -> None:
        self.send_response(answer.status_code)
        for name, value in answer.headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(answer.content)

    def log_message(self, *args) -> None:
        pass


class FakeSentry(ThreadingHTTPServer):
    """Sentry's API on this host, with the issues that a test adds to each organization. An
    organization with no issue has no project. As Sentry does, the server keeps the first
    seen time of each issue apart from the ``firstSeen`` that it lists, the time of the
    earliest event of the issue. It keeps the path and the query of each request."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), SentryApi)
        self.start = datetime.now(UTC)
        self.organizations = {}
        self.first_seen = {}
        self.page_size = 100
        self.requests = []

    def at(self, **after_start) -> str:
        """The time ``after_start`` after the start of the test, as Sentry writes it."""
        return (self.start + timedelta(**after_start)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def add_issue(self, organization: str, project: str, **after_start) -> dict:
        """Add an issue of ``project`` that Sentry first saw ``after_start`` after the start
        of the test, and return it as Sentry lists it."""
        issues = self.organizations.setdefault(organization, [])
        issue_id = str(4001 + sum(map(len, self.organizations.values())))
        first_seen = self.at(**after_start)
        self.first_seen[issue_id] = datetime.fromisoformat(first_seen)
        issue = {
            **ISSUE,
            "id": issue_id,
            "shortId": f"{project.upper()}-{issue_id}",
            "culprit": "app.views in divide",
            "level": "error",
            "project": {"slug": project},
            "permalink": f"https://{organization}.sentry.io/issues/{issue_id}/",
            "firstSeen": first_seen,
            "lastSeen": first_seen,
            "count": "1",
        }
        issues.append(issue)
        return issue


@pytest.fixture
def fake_sentry(client):
    server = FakeSentry()
    client.url = f"http://127.0.0.1:{server.server_port}/api/0"
    # shutdown() waits up to one poll interval.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


async def poll(client, position, **arguments) -> tuple[dict, list[dict]]:
    """One poll of the watcher. Druks keeps the position as JSON between two polls."""
    position, items = await client.list_new_issues(position, **arguments)
    return json.loads(json.dumps(position)), items


def ids(items: list[dict]) -> list[str]:
    return [item["issue_id"] for item in items]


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


async def test_the_first_poll_gives_the_position_of_now_and_no_poll_gives_an_older_issue(
    client, fake_sentry
):
    # Sentry first saw this issue at the start of the test, just before the first poll.
    fake_sentry.add_issue("acme", "web")

    position, items = await poll(client, None)

    assert items == []
    assert fake_sentry.requests == []
    since = datetime.fromisoformat(position["since"])
    assert fake_sentry.start <= since <= datetime.now(UTC)
    new = fake_sentry.add_issue("acme", "web", minutes=1)
    position, items = await poll(client, position)
    assert ids(items) == [new["id"]]
    # The lookback before the new issue reaches the issue before the first poll.
    assert await poll(client, position) == (position, [])


async def test_a_poll_gives_the_new_issues_of_each_organization_and_page_oldest_first(
    client, fake_sentry
):
    fake_sentry.page_size = 2
    fake_sentry.add_issue("acme", "web", hours=-1)
    position, _ = await poll(client, None)
    first = fake_sentry.add_issue("acme", "api", minutes=1)
    first["level"] = "warning"
    second = fake_sentry.add_issue("acme-labs", "app", minutes=2)
    # A person can resolve an issue before the poll.
    third = fake_sentry.add_issue("acme", "web", minutes=3)
    third["status"] = "resolved"
    fourth = fake_sentry.add_issue("acme", "web", minutes=4)
    fifth = fake_sentry.add_issue("acme-labs", "app", minutes=5)

    _, items = await poll(client, position)

    assert ids(items) == [issue["id"] for issue in (first, second, third, fourth, fifth)]
    assert items[0] == {
        "issue_id": "4002",
        "short_id": "API-4002",
        "title": "ZeroDivisionError: division by zero",
        "culprit": "app.views in divide",
        "level": "warning",
        "project": "api",
        "url": "https://acme.sentry.io/issues/4002/",
        "first_seen": fake_sentry.at(minutes=1),
    }
    search = {"query": [f"firstSeen:>={position['since']}"], "sort": ["new"], "project": ["-1"]}
    assert fake_sentry.requests == [
        ("/api/0/organizations/", {}),
        ("/api/0/organizations/acme/issues/", search),
        ("/api/0/organizations/acme/issues/", {**search, "cursor": ["0:2:0"]}),
        ("/api/0/organizations/acme-labs/issues/", search),
    ]


async def test_a_poll_reads_past_an_organization_with_no_project(client, fake_sentry):
    position, _ = await poll(client, None)
    fake_sentry.organizations["acme"] = []
    new = fake_sentry.add_issue("acme-labs", "web", minutes=1)

    _, items = await poll(client, position)

    assert ids(items) == [new["id"]]


async def test_a_project_slug_keeps_the_new_issues_of_each_project_with_that_slug(
    client, fake_sentry
):
    position, _ = await poll(client, None)
    web = fake_sentry.add_issue("acme", "web", minutes=1)
    fake_sentry.add_issue("acme", "api", minutes=2)
    other_web = fake_sentry.add_issue("acme-labs", "web", minutes=3)

    _, items = await poll(client, position, project="web")

    assert ids(items) == [web["id"], other_web["id"]]


async def test_the_issues_of_another_project_move_the_search_on(client, fake_sentry):
    position, _ = await poll(client, None)
    fake_sentry.add_issue("acme", "api", hours=2)

    position, items = await poll(client, position, project="web")

    assert items == []
    # Else each poll reads again each issue of api since the last issue of web.
    assert datetime.fromisoformat(position["since"]) == datetime.fromisoformat(
        fake_sentry.at(hours=1)
    )


async def test_a_burst_over_the_limit_comes_oldest_first_over_two_polls_even_within_a_second(
    client, fake_sentry
):
    position, _ = await poll(client, None)
    earlier = [fake_sentry.add_issue("acme", "web", minutes=1)["id"] for _ in range(40)]
    # The limit of the first poll falls between two issues of this second.
    later = [fake_sentry.add_issue("acme", "web", minutes=2)["id"] for _ in range(20)]

    position, first = await poll(client, position)
    position, second = await poll(client, position)

    assert len(first) == 50
    assert sorted(ids(first[:40])) == sorted(earlier)
    assert sorted(ids(first[40:] + second)) == sorted(later)
    assert await poll(client, position) == (position, [])


async def test_a_late_issue_comes_after_a_poll_that_leaves_issues_waiting(client, fake_sentry):
    position, _ = await poll(client, None)
    published = [fake_sentry.add_issue("acme", "web", hours=2)["id"] for _ in range(50)]
    waiting = fake_sentry.add_issue("acme", "web", hours=4)
    position, items = await poll(client, position)
    assert sorted(ids(items)) == sorted(published)

    # Sentry lists an issue late, first seen 15 minutes before the newest published issue.
    late = fake_sentry.add_issue("acme", "web", hours=1, minutes=45)
    _, items = await poll(client, position)

    assert ids(items) == [late["id"], waiting["id"]]


async def test_a_new_event_or_a_regression_of_a_sent_issue_sends_nothing(client, fake_sentry):
    position, _ = await poll(client, None)
    known = fake_sentry.add_issue("acme", "web", minutes=1)
    regressed = fake_sentry.add_issue("acme", "web", minutes=2)
    position, items = await poll(client, position)
    assert ids(items) == [known["id"], regressed["id"]]

    known.update(lastSeen=fake_sentry.at(minutes=10), count="2")
    regressed.update(substatus="regressed", lastSeen=fake_sentry.at(minutes=11), count="2")

    assert await poll(client, position) == (position, [])


async def test_an_issue_with_an_event_from_before_the_search_comes_once(client, fake_sentry):
    position, _ = await poll(client, None)
    issue = fake_sentry.add_issue("acme", "web", minutes=1)
    # An event that comes late with a time before the first poll is the earliest event of the
    # issue. Sentry lists its time, and it still searches the first seen time that it keeps.
    issue["firstSeen"] = fake_sentry.at(minutes=-1)

    position, items = await poll(client, position)

    assert ids(items) == [issue["id"]]
    assert await poll(client, position) == (position, [])


async def test_an_issue_that_sentry_lists_late_comes_only_inside_the_lookback(client, fake_sentry):
    position, _ = await poll(client, None)
    newest = fake_sentry.add_issue("acme", "web", hours=2)
    position, items = await poll(client, position)
    assert ids(items) == [newest["id"]]
    since = position["since"]

    # Sentry lists two issues after the poll, first seen before the newest issue.
    late = fake_sentry.add_issue("acme", "web", hours=1, minutes=30)
    fake_sentry.add_issue("acme", "web", minutes=30)
    position, items = await poll(client, position)

    assert ids(items) == [late["id"]]
    assert position == {"since": since, "sent_issues": [late["id"], newest["id"]]}
    later = fake_sentry.add_issue("acme", "web", hours=3, minutes=30)
    position, items = await poll(client, position)
    assert ids(items) == [later["id"]]
    # The search of this poll starts after the issues sent before, so they leave the position.
    position, items = await poll(client, position)
    assert (position["sent_issues"], items) == ([later["id"]], [])
