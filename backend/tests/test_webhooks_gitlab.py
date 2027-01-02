import base64
import hashlib
import hmac
import json
import time
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.testing import make_settings
from fastapi import HTTPException

# The example of Svix's guide to checking a signature by hand. GitLab signs as Standard
# Webhooks says, and Standard Webhooks signs as Svix does.
SIGNING_TOKEN = "whsec_plJ3nmyCDGBKInavdOK15jsl"
DELIVERY_ID = "msg_loFOjxBNrRLzqYUf"
SIGNED_AT = 1731705121
BODY = b'{"event_type":"ping","data":{"success":true}}'
SIGNATURE = "v1,rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlIktD0="
# The signature of another example of Svix, with another secret.
OTHER_SIGNATURE = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
SHA = "e59094b8de0f2f91abbe4760a52d9137260252d8"
PROJECT = {"id": 42, "name": "Web", "path_with_namespace": "acme/web"}
USER = {"id": 7, "name": "Ana Lima", "username": "ana"}
ISSUE = {
    "object_kind": "issue",
    "user": USER,
    "project": PROJECT,
    "object_attributes": {
        "id": 301,
        "iid": 23,
        "title": "Fix the login",
        "type": "Issue",
        "state": "opened",
        "action": "open",
    },
}
# GitLab sends each work item that is not an issue, such as a task, as a work_item.
TASK = {
    **ISSUE,
    "object_kind": "work_item",
    "object_attributes": {**ISSUE["object_attributes"], "id": 302, "iid": 24, "type": "Task"},
}
MERGE_REQUEST = {
    "object_kind": "merge_request",
    "user": USER,
    "project": PROJECT,
    "object_attributes": {
        "id": 93,
        "iid": 16,
        "title": "Fix the login",
        "source_branch": "fix-login",
        "target_branch": "main",
        "state": "merged",
        "action": "merge",
    },
}
PIPELINE = {
    "object_kind": "pipeline",
    "object_attributes": {
        "id": 31,
        "iid": 3,
        "ref": "fix-login",
        "sha": SHA,
        "source": "merge_request_event",
        "status": "failed",
    },
    "merge_request": {"id": 93, "iid": 16, "title": "Fix the login", "state": "opened"},
    "user": USER,
    "project": PROJECT,
}
# GitLab sends null as the merge request of a pipeline of a push to a branch.
BRANCH_PIPELINE = {
    **PIPELINE,
    "object_attributes": {
        **PIPELINE["object_attributes"],
        "id": 32,
        "iid": 4,
        "ref": "main",
        "source": "push",
        "status": "success",
    },
    "merge_request": None,
}
PUSH = {
    "object_kind": "push",
    "ref": "refs/heads/main",
    "user_username": "ana",
    "project": {**PROJECT, "default_branch": "main"},
    "commits": [],
}
# A push to another branch than the default one.
BRANCH_PUSH = {**PUSH, "ref": "refs/heads/fix-login"}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: triage
workflows:
  - name: read_issue
    runs:
      onEvent:
        gitlab.issue_changed:
          when: "{{ event.project_path == 'acme/web' and event.action == 'open' }}"
    inputs:
      - {name: issue_iid, type: number}
    steps:
      - name: read
        run: |
          issue_iid=$(jq -r .workflow.issue_iid)
          curl -s "https://gitlab.com/api/v4/projects/acme%2Fweb/issues/$issue_iid" \\
            -H "Authorization: Bearer $GITLAB_API_KEY"
        secrets: [gitlab.api_key]
"""


def sign(delivery_id: str, sent_at: int, body: bytes) -> str:
    """The webhook-signature of a delivery: v1, and the HMAC-SHA256 of its id, its time and
    ``body`` with the key of the signing token, in base64."""
    key = base64.b64decode(SIGNING_TOKEN.removeprefix("whsec_"))
    digest = hmac.new(key, f"{delivery_id}.{sent_at}.".encode() + body, hashlib.sha256).digest()
    return f"v1,{base64.b64encode(digest).decode()}"


@pytest.fixture
def webhooks(declared_services, monkeypatch):
    # No app of the suite uses GitLab, so only these tests declare it.
    service_registry.register(import_module("druks.services.gitlab").Gitlab)
    module = import_module("druks.services.gitlab.webhooks")
    card = SimpleNamespace(
        identity={"username": "project_42_bot_8b1f5a"},
        secrets={"api_key": "glpat-secret-gitlab-token", "webhook_secret": SIGNING_TOKEN},
    )
    monkeypatch.setattr(module.Gitlab, "get", AsyncMock(return_value=card))
    return module


def deliver(webhooks, tmp_path, headers):
    """A delivery of GitLab, with the id, the time and the body of the example of Svix."""
    events = webhooks.GitlabEvents(
        request=SimpleNamespace(
            headers={"webhook-id": DELIVERY_ID, "webhook-timestamp": str(SIGNED_AT), **headers}
        ),
        kwargs={},
        settings=make_settings(tmp_path),
    )
    events.raw_body = BODY
    return events


async def test_gitlab_delivering_an_event_again_publishes_it_one_time(
    webhooks, druks_client, monkeypatch
):
    published = []

    async def publish(_session, name, **facts):
        published.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)

    for delivery_id, payload in [
        ("0f8e2c1a-5b7d-4e3f-9a6b-1c2d3e4f5a6b", ISSUE),
        ("0f8e2c1a-5b7d-4e3f-9a6b-1c2d3e4f5a6b", ISSUE),
        ("7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", TASK),
        ("3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f", MERGE_REQUEST),
        ("9e0f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b", PIPELINE),
        ("5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d", BRANCH_PIPELINE),
        ("1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e", PUSH),
        ("6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c", BRANCH_PUSH),
    ]:
        body = json.dumps(payload).encode()
        sent_at = int(time.time())
        answer = await druks_client.post(
            "/_external/gitlab/events/",
            content=body,
            headers={
                "webhook-id": delivery_id,
                "webhook-timestamp": str(sent_at),
                "webhook-signature": sign(delivery_id, sent_at, body),
            },
        )
        assert answer.status_code == 200

    project = {"project_id": 42, "project_path": "acme/web"}
    issue = {"issue_iid": 23, "action": "open", "state": "opened"}
    merge_request = {"merge_request_iid": 16, "action": "merge", "state": "merged"}
    pipeline = {"pipeline_id": 31, "ref": "fix-login", "sha": SHA, "status": "failed"}
    branch_pipeline = {"pipeline_id": 32, "ref": "main", "sha": SHA, "status": "success"}
    assert published == [
        ("gitlab.issue_changed", {**project, **issue}),
        ("gitlab.merge_request_changed", {**project, **merge_request}),
        ("gitlab.pipeline_changed", {**project, **pipeline, "merge_request_iid": 16}),
        ("gitlab.pipeline_changed", {**project, **branch_pipeline, "merge_request_iid": None}),
        ("gitlab.repo_pushed", {**project, "to_default_branch": True}),
        ("gitlab.repo_pushed", {**project, "to_default_branch": False}),
    ]


@pytest.mark.parametrize(
    ("headers", "age", "is_authentic"),
    [
        ({"webhook-signature": SIGNATURE}, 0, True),
        ({"webhook-signature": f"{OTHER_SIGNATURE} {SIGNATURE}"}, 0, True),
        ({"webhook-signature": OTHER_SIGNATURE}, 0, False),
        ({"webhook-signature": SIGNATURE}, 301, False),
        ({"x-gitlab-token": "my-secret-token"}, 0, False),
    ],
    ids=["signed", "one of two signatures", "another signing token", "old", "secret token"],
)
async def test_a_delivery_is_authentic_only_with_a_new_signature_of_the_signing_token(
    webhooks, tmp_path, monkeypatch, headers, age, is_authentic
):
    monkeypatch.setattr(time, "time", lambda: SIGNED_AT + age)

    assert await deliver(webhooks, tmp_path, headers).request_is_authentic() is is_authentic


async def test_a_card_with_no_signing_token_refuses_each_delivery(webhooks, tmp_path, monkeypatch):
    card = SimpleNamespace(identity={}, secrets={"api_key": "glpat-secret-gitlab-token"})
    monkeypatch.setattr(webhooks.Gitlab, "get", AsyncMock(return_value=card))

    with pytest.raises(HTTPException) as refused:
        await deliver(webhooks, tmp_path, {}).request_is_authentic()

    assert refused.value.status_code == 401
    assert "no webhook signing token" in refused.value.detail


def test_a_workflow_of_an_app_file_starts_on_an_issue_of_one_project(webhooks, tmp_path):
    app_file = tmp_path / "triage.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
