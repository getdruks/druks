import base64
import hashlib
import hmac
import time

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from .services import Gitlab

# GitLab asks a receiver to refuse a signature that is not recent, as a replay. The libraries
# of Standard Webhooks, which GitLab follows, take five minutes.
SIGNATURE_TOLERANCE_SECONDS = 300


class ProjectEvent(WebhookEvent):
    # The project, by its ID and by its full path, such as acme/web. A rename or a move changes
    # the path of a project, and not its ID.
    project_id: int
    project_path: str


class IssueChanged(ProjectEvent):
    name = "gitlab.issue_changed"
    event_label = "An issue changes in GitLab"
    # The number of the issue in its project, which the calls of the client take.
    issue_iid: int
    # GitLab's action: open, close, reopen or update.
    action: str
    state: str


class MergeRequestChanged(ProjectEvent):
    name = "gitlab.merge_request_changed"
    event_label = "A merge request changes in GitLab"
    merge_request_iid: int
    # GitLab's action, such as open, update, approved, merge or close.
    action: str
    state: str


class PipelineChanged(ProjectEvent):
    name = "gitlab.pipeline_changed"
    event_label = "A pipeline changes in GitLab"
    pipeline_id: int
    ref: str
    sha: str
    status: str
    # None for a pipeline that is not the pipeline of a merge request.
    merge_request_iid: int | None


class RepoPushed(ProjectEvent):
    name = "gitlab.repo_pushed"
    event_label = "Somebody pushes to a project in GitLab"
    to_default_branch: bool


class GitlabEvents(Webhook):
    """Verifies the signature that GitLab makes with the signing token of the webhook, then
    publishes each change to an issue, a merge request or a pipeline as a normalized fact."""

    provider = "gitlab"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await Gitlab.get()).secrets.get("webhook_secret")
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "GitLab is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        if not secret:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "The GitLab connection has no webhook signing token. Paste the signing token "
                "of the webhook in Settings → Connections → Services.",
            )
        headers = self.request.headers
        delivery_id = headers.get("webhook-id", "")
        sent_at = headers.get("webhook-timestamp", "")
        # GitLab signs the id and the time of the delivery with its body, with the key that the
        # signing token holds in base64 after whsec_.
        key = base64.b64decode(secret.removeprefix("whsec_"))
        signed = f"{delivery_id}.{sent_at}.".encode() + self.raw_body
        expected = b"v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
        # The header is a list of signatures, separated by spaces, each ``v1,<signature>``.
        signatures = headers.get("webhook-signature", "").split()
        return (
            sent_at.isascii()
            and sent_at.isdigit()
            and abs(time.time() - int(sent_at)) <= SIGNATURE_TOLERANCE_SECONDS
            and any(hmac.compare_digest(expected, signature.encode()) for signature in signatures)
        )

    def get_delivery_key(self) -> str:
        # GitLab sends each retry of a delivery with the same webhook-id.
        return self.request.headers["webhook-id"]

    def get_action(self) -> str:
        # GitLab sends an issue as the object_kind issue, and each other work item, such as a
        # task, as work_item.
        return self.data["object_kind"]

    async def on_issue(self) -> Response:
        issue = self.data["object_attributes"]
        await IssueChanged(
            **self._project(),
            issue_iid=issue["iid"],
            action=issue["action"],
            state=issue["state"],
        ).publish()
        return JSONResponse({"accepted": True})

    async def on_merge_request(self) -> Response:
        merge_request = self.data["object_attributes"]
        await MergeRequestChanged(
            **self._project(),
            merge_request_iid=merge_request["iid"],
            action=merge_request["action"],
            state=merge_request["state"],
        ).publish()
        return JSONResponse({"accepted": True})

    async def on_pipeline(self) -> Response:
        pipeline = self.data["object_attributes"]
        merge_request = self.data["merge_request"]
        await PipelineChanged(
            **self._project(),
            pipeline_id=pipeline["id"],
            ref=pipeline["ref"],
            sha=pipeline["sha"],
            status=pipeline["status"],
            merge_request_iid=merge_request["iid"] if merge_request else None,
        ).publish()
        return JSONResponse({"accepted": True})

    async def on_push(self) -> Response:
        project = self.data["project"]
        await RepoPushed(
            **self._project(),
            to_default_branch=self.data["ref"] == f"refs/heads/{project['default_branch']}",
        ).publish()
        return JSONResponse({"accepted": True})

    def _project(self) -> dict:
        """The fields of each event, for the project of this delivery."""
        project = self.data["project"]
        return {"project_id": project["id"], "project_path": project["path_with_namespace"]}
