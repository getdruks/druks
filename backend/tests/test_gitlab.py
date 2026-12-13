import base64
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
from pydantic import ValidationError

API = "https://gitlab.com/api/v4"
PROJECT = f"{API}/projects/acme%2Fweb"
TOKEN = "glpat-secret-gitlab-token"
# A key of 32 bytes, as GitLab generates one.
SIGNING_TOKEN = f"whsec_{base64.b64encode(b'druks-gitlab-signing-key-32bytes').decode()}"
BOT = {"id": 9001, "username": "project_42_bot_8b1f5a", "name": "Druks", "bot": True}
ISSUE = {"id": 301, "iid": 23, "project_id": 42, "title": "Fix the login", "state": "opened"}
MERGE_REQUEST = {
    "id": 93,
    "iid": 16,
    "project_id": 42,
    "title": "Fix the login",
    "state": "opened",
    "head_pipeline": {"id": 31, "status": "running"},
}
PIPELINE = {
    "id": 31,
    "iid": 3,
    "project_id": 42,
    "ref": "main",
    "sha": "e59094b8de0f2f91abbe4760a52d9137260252d8",
    "status": "failed",
}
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
          curl -s "https://gitlab.com/api/v4/projects/acme%2Fweb/issues?state=opened" \\
            -H "Authorization: Bearer $GITLAB_API_KEY"
        secrets: [gitlab.api_key]
"""


def listed(*objects, **headers) -> httpx.Response:
    return httpx.Response(200, headers=headers, json=list(objects))


@pytest.fixture
def gitlab(declared_services):
    # No app of the suite uses GitLab, so only the tests that need it declare it.
    module = import_module("druks.services.gitlab")
    service_registry.register(module.Gitlab)
    return module


@pytest.fixture
def gitlab_api(monkeypatch):
    """GitLab: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(gitlab):
    return gitlab.Gitlab.settings_model(api_key=TOKEN, webhook_secret=SIGNING_TOKEN)


@pytest.fixture
async def client(gitlab, monkeypatch):
    card = SimpleNamespace(
        identity={"username": BOT["username"]},
        secrets={"api_key": TOKEN},
    )
    monkeypatch.setattr(gitlab.Gitlab, "get", AsyncMock(return_value=card))
    return await gitlab.Gitlab.get_client()


def test_the_card_sends_the_token_only_to_gitlab_com(gitlab):
    assert gitlab.Gitlab.host == "gitlab.com"
    assert "api_host" not in gitlab.Gitlab.settings_model.model_fields


def test_the_card_refuses_the_secret_token_of_a_webhook(gitlab):
    with pytest.raises(ValidationError, match="not its secret token"):
        gitlab.Gitlab.settings_model(api_key=TOKEN, webhook_secret="my-secret-token")


async def test_the_card_names_the_user_of_the_token(gitlab, gitlab_api):
    gitlab_api.answers = [httpx.Response(200, json=BOT)]
    settings = gitlab.Gitlab.settings_model(api_key=TOKEN)

    assert await gitlab.Gitlab.verify(settings) == {"username": "project_42_bot_8b1f5a"}

    [request] = gitlab_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/user"))
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_card_refuses_a_token_that_gitlab_does_not_accept(gitlab, settings, gitlab_api):
    gitlab_api.answers = [httpx.Response(401, json={"message": "401 Unauthorized"})]

    with pytest.raises(ServiceConnectError) as raised:
        await gitlab.Gitlab.verify(settings)

    assert str(raised.value) == f"GitLab answered GET {API}/user with HTTP 401: 401 Unauthorized"


async def test_the_card_refuses_a_token_when_gitlab_gives_no_answer(
    gitlab, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await gitlab.Gitlab.verify(settings)

    assert str(raised.value) == "Druks could not reach GitLab. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_gitlab_its_json_with_the_token(client, gitlab_api):
    opened = {"state": "opened"}
    issue = {"title": "Fix the login", "labels": "bug"}
    note = {"body": "The fix is in !16."}
    issue_note = {"id": 1201, "body": "The fix is in !16.", "noteable_type": "Issue"}
    merge_request_note = {**issue_note, "id": 1202, "noteable_type": "MergeRequest"}
    gitlab_api.answers = [
        listed(ISSUE),
        httpx.Response(200, json=ISSUE),
        httpx.Response(201, json=ISSUE),
        httpx.Response(201, json=issue_note),
        listed(MERGE_REQUEST),
        httpx.Response(200, json=MERGE_REQUEST),
        httpx.Response(201, json=merge_request_note),
        listed(PIPELINE),
        httpx.Response(200, json=PIPELINE),
    ]

    assert await client.list_issues("acme/web", opened) == [ISSUE]
    assert await client.get_issue("acme/web", 23) == ISSUE
    assert await client.create_issue("acme/web", issue) == ISSUE
    assert await client.create_issue_note("acme/web", 23, note) == issue_note
    assert await client.list_merge_requests("acme/web", opened) == [MERGE_REQUEST]
    assert await client.get_merge_request("acme/web", 16) == MERGE_REQUEST
    assert await client.create_merge_request_note("acme/web", 16, note) == merge_request_note
    assert await client.list_pipelines("acme/web", {"ref": "main"}) == [PIPELINE]
    # A call names its project by its ID too.
    assert await client.get_pipeline(42, 31) == PIPELINE

    assert [(request.method, request.url) for request in gitlab_api.requests] == [
        ("GET", httpx.URL(f"{PROJECT}/issues", params={**opened, "per_page": 100})),
        ("GET", httpx.URL(f"{PROJECT}/issues/23")),
        ("POST", httpx.URL(f"{PROJECT}/issues")),
        ("POST", httpx.URL(f"{PROJECT}/issues/23/notes")),
        ("GET", httpx.URL(f"{PROJECT}/merge_requests", params={**opened, "per_page": 100})),
        ("GET", httpx.URL(f"{PROJECT}/merge_requests/16")),
        ("POST", httpx.URL(f"{PROJECT}/merge_requests/16/notes")),
        ("GET", httpx.URL(f"{PROJECT}/pipelines", params={"ref": "main", "per_page": 100})),
        ("GET", httpx.URL(f"{API}/projects/42/pipelines/31")),
    ]
    assert {request.headers["Authorization"] for request in gitlab_api.requests} == {
        f"Bearer {TOKEN}"
    }
    written = [gitlab_api.requests[index] for index in (2, 3, 6)]
    assert [json.loads(request.content) for request in written] == [issue, note, note]


@pytest.mark.parametrize(
    "headers",
    [
        {"x-next-page": "2"},
        {"link": '<https://elsewhere.example/unrelated?state=closed&page=2>; rel="next"'},
    ],
    ids=["page number", "link only"],
)
async def test_a_list_reads_each_page_at_the_original_address(client, gitlab_api, headers):
    older = {**ISSUE, "id": 300, "iid": 22, "title": "Add a dark theme"}
    gitlab_api.answers = [listed(ISSUE, **headers), listed(older)]

    assert await client.list_issues("acme/web", {"state": "opened"}) == [ISSUE, older]

    assert {request.headers["Authorization"] for request in gitlab_api.requests} == {
        f"Bearer {TOKEN}"
    }
    assert [request.url for request in gitlab_api.requests] == [
        httpx.URL(f"{PROJECT}/issues", params={"state": "opened", "per_page": 100}),
        httpx.URL(f"{PROJECT}/issues", params={"state": "opened", "per_page": 100, "page": 2}),
    ]


@pytest.mark.parametrize(
    ("call", "request_line", "answer", "reason"),
    [
        (
            lambda client: client.get_issue("acme/web", 23),
            f"GET {PROJECT}/issues/23",
            httpx.Response(404, json={"message": "404 Project Not Found"}),
            "HTTP 404: 404 Project Not Found",
        ),
        (
            lambda client: client.create_issue_note("acme/web", 23, {"body": "Fixed in !16."}),
            f"POST {PROJECT}/issues/23/notes",
            httpx.Response(
                403,
                json={
                    "error": "insufficient_scope",
                    "error_description": (
                        "The request requires higher privileges than provided by the access token."
                    ),
                    "scope": "api",
                },
            ),
            "HTTP 403: insufficient_scope: The request requires higher privileges than provided "
            "by the access token.",
        ),
        (
            lambda client: client.create_issue("acme/web", {"labels": "bug"}),
            f"POST {PROJECT}/issues",
            httpx.Response(400, json={"error": "title is missing"}),
            "HTTP 400: title is missing",
        ),
        (
            lambda client: client.create_issue("acme/web", {"title": "Fix the login " * 20}),
            f"POST {PROJECT}/issues",
            httpx.Response(
                400, json={"message": {"title": ["is too long (maximum is 255 characters)"]}}
            ),
            'HTTP 400: {"title": ["is too long (maximum is 255 characters)"]}',
        ),
        (
            lambda client: client.list_issues("acme/web"),
            f"GET {PROJECT}/issues",
            httpx.Response(429, headers={"Retry-After": "60"}, text="Retry later"),
            "HTTP 429: Too Many Requests",
        ),
    ],
    ids=["project out of reach", "scope denied", "missing field", "refused field", "rate limit"],
)
async def test_a_refused_call_raises_the_error_of_gitlab(
    gitlab, client, gitlab_api, call, request_line, answer, reason
):
    gitlab_api.answers = [answer]

    with pytest.raises(gitlab.GitlabError) as raised:
        await call(client)

    assert str(raised.value) == f"GitLab answered {request_line} with {reason}"


def test_a_step_of_an_app_file_takes_the_token_of_gitlab(gitlab, tmp_path):
    app_file = tmp_path / "triage.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
