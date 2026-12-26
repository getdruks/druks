from datetime import datetime
from typing import Literal

from pydantic import AliasPath, BaseModel, ConfigDict, Field

from druks import ui
from druks.chat.schemas import ReminderResponse
from druks.durable.enums import RunState
from druks.durable.schemas import ArtifactDescriptor, RunResponse
from druks.notifications.datastructures import LoginNoticeReason
from druks.schedules.schemas import ScheduleResponse, ToolField
from druks.schemas import Schema


class ResumeRequest(BaseModel):
    # The operator's decision on a parked run: a control id the ask offered, an answer
    # per question (an offered option id or the operator's own words), each text of the
    # ask that the operator changed, and an optional free-text note. The control is
    # checked against the stored ask; the rest is content, never control flow.
    model_config = ConfigDict(str_strip_whitespace=True)
    control: str
    answers: dict[str, str] = Field(default_factory=dict)
    edits: dict[str, str] = Field(default_factory=dict)
    note: str = ""


class CancelRunResponse(Schema):
    run: str
    result: Literal["cancelled", "already_cancelled"]


class RetryRunResponse(Schema):
    run: str
    message: str


class RunDetailResponse(Schema):
    # The run's work item; None for a run about no work item.
    subject: dict[str, str] | None
    run: RunResponse
    # The renderable outputs of the run's calls, oldest call first.
    documents: list[ArtifactDescriptor]
    # The text answers of the run's steps, by name. Only a run of a manifest file has them.
    texts: dict[str, str]


class IssuedSandboxSecretResponse(Schema):
    # What a sandbox got for one of its secrets at one time. It holds no secret value. A
    # pasted provider key has no line: Druks gives it to the box at creation.
    model_config = ConfigDict(from_attributes=True)

    sandbox: str = Field(
        validation_alias=AliasPath("secret_ref", "identity", "scoped_to"),
        description='"workflow" for the sandbox that a run keeps for all its steps. A step '
        "name otherwise.",
    )
    name: str
    secret_id: str = Field(
        validation_alias=AliasPath("secret_ref", "secret_id"),
        description="The vault row that Druks reads the secret from.",
    )
    kind: str = Field(
        validation_alias=AliasPath("secret_ref", "secret", "kind"),
        description="The kind of that vault row, such as app_key or subscription.",
    )
    resources: list[str] = Field(
        validation_alias=AliasPath("secret_ref", "resources"),
        description="What the token covers, such as repositories.",
    )
    issued_at: datetime = Field(description="When Druks gave the sandbox the value, or refused it.")
    fingerprint: str = Field(
        description="A digest of the value under the installation's key. The same value has "
        "the same one in every sandbox. Empty when the sandbox got no value."
    )
    expires_at: datetime | None
    audience: str = Field(
        description="The vault row that keeps a minted token. For a GitHub App token it names "
        "the installation and the repositories. Empty for any other value."
    )
    minted_at: datetime | None = Field(description="When Druks wrote that vault row.")
    error: str = Field(description="Why the sandbox got no value. Empty when it got one.")


class OpenWorkflowResponse(Schema):
    app: str | None
    state: RunState
    run: str = Field(description="What get_gate, cancel_run, and retry_run take.")
    latest_agent_call: str | None = Field(
        description="What get_agent_call takes; null before the first call."
    )
    failure: str | None
    created_at: datetime


class OpenSubjectResponse(Schema):
    subject_type: str
    subject_id: str
    subject_key: str
    workflows: list[OpenWorkflowResponse]


class OpenSubjectsResponse(Schema):
    subjects: list[OpenSubjectResponse]


class InboxWorkflowQuestion(Schema):
    run: str
    app: str | None
    asked_at: datetime
    unread_notification: str | None
    title: str
    question: str
    subject_type: str | None
    subject_id: str | None
    subject_label: str | None
    parents: list[ui.Link]


class InboxChatQuestion(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation: str
    asked_at: datetime
    title: str


class InboxNotice(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    asked_at: datetime
    unread_notification: str | None
    reason: LoginNoticeReason
    body: str
    login_name: str
    login_expires_at: datetime | None
    profile_id: str | None


InboxItem = InboxWorkflowQuestion | InboxChatQuestion | InboxNotice


class ClosedNotice(InboxNotice):
    # A notice that is closed has no mark.
    unread_notification: None = None
    done_at: datetime
    username: str


class InboxAnswer(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run: str
    app: str | None
    title: str
    subject_type: str | None
    subject_id: str | None
    subject_label: str | None
    parents: list[ui.Link]
    asked_at: datetime
    question: str | None
    context: str | None
    questions: list[dict]
    editable_texts: list[dict]
    artifact_id: str | None
    artifact_title: str | None
    is_approval: bool
    done_at: datetime
    username: str | None
    action: str | None
    note: str | None
    answers: dict[str, str]


class InboxDonePage(Schema):
    items: list[InboxAnswer | ClosedNotice]
    has_more: bool


class WorkflowUpdate(Schema):
    model_config = ConfigDict(from_attributes=True)

    run: str
    workflow: str | None
    started_at: datetime
    started_by: str | None
    app: str | None
    title: str
    subject_type: str | None
    subject_id: str | None
    parents: list[ui.Link]
    at: datetime
    unread_notification: str | None
    failure: str | None
    reconnect: dict[str, str] | None
    can_retry: bool
    provider: str | None
    resumes_at: datetime | None


class FileUpdate(Schema):
    model_config = ConfigDict(from_attributes=True)

    file: str
    # The kind that the file gives. A file that is not valid can give none.
    kind: str | None
    title: str
    at: datetime
    # A watcher with no problem is in the list because no workflow takes its event.
    problems: list[str]


class SkillUpdate(Schema):
    model_config = ConfigDict(from_attributes=True)

    collection: str
    title: str
    at: datetime
    unread_notification: str | None
    sync_failure: str


class FinishedUpdate(Schema):
    """A workflow that finished for a web chat. ``id`` is the notice of its person. The
    item leaves when the person opens the chat."""

    id: str
    conversation: str
    title: str
    at: datetime


InboxUpdate = WorkflowUpdate | FileUpdate | SkillUpdate | FinishedUpdate


class DashboardWaitingCounts(Schema):
    total: int
    by_app: dict[str, int]
    by_page: dict[str, int]


class ScheduledRow(Schema):
    id: int
    key: str


class RowWithEmptyNeeds(ScheduledRow):
    needs: list[str]


class ScheduledRows(Schema):
    """What a tick of a workflow on a record did with each row: its event ``rows``. A
    row is up to date when the workflow has ``skipUnchanged`` and nothing changed for the
    row since its last finished run."""

    started: list[ScheduledRow]
    empty_needs: list[RowWithEmptyNeeds]
    up_to_date: list[ScheduledRow]


class ScheduledRun(Schema):
    model_config = ConfigDict(from_attributes=True)

    run: str
    status: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # Only a finished tick of a workflow on a record has one.
    rows: ScheduledRows | None


class DashboardSchedule(Schema):
    app: str | None
    kind: str
    cron: str | None
    default_cron: str
    enabled: bool
    timezone: str
    next_run_at: datetime | None
    runs: list[ScheduledRun]


class DashboardAgentSchedule(ScheduleResponse):
    """A schedule of the caller with an agent. Its cron is in the timezone of the account."""

    agent: str | None
    channel: str | None
    task: str | None
    room: str | None
    fields: list[ToolField]
    timezone: str
    next_run_at: datetime | None
    is_enabled: bool
    runs: list[ScheduledRun]


class DashboardReminder(ReminderResponse):
    """A reminder of the caller. Its cron is empty when it sends once."""

    agent: str | None = Field(
        default=None, validation_alias=AliasPath("conversation", "agent", "name")
    )
    timezone: str = Field(validation_alias=AliasPath("account", "local_timezone"))


class DashboardSchedules(Schema):
    rows: list[DashboardSchedule]
    schedules: list[DashboardAgentSchedule]
    reminders: list[DashboardReminder]


class ArtifactContent(Schema):
    # A call's renderable output, served to the in-app review so it can show the
    # plan (or other markdown) beside its controls.
    kind: str
    title: str
    content: str
