from datetime import datetime
from typing import Literal

from pydantic import AliasPath, BaseModel, ConfigDict, Field

from druks.apps.schemas import Operation
from druks.durable.enums import RunState
from druks.durable.schemas import RunResponse, StartedRun
from druks.schemas import Schema
from druks.ui import Page


class ResumeRequest(BaseModel):
    # The operator's decision on a parked run: a control id the ask offered, an answer
    # per question (an offered option id or the operator's own words), and an optional
    # free-text note. The control is checked against the stored ask; answers and note
    # are content for the next agent prompt, never control flow.
    model_config = ConfigDict(str_strip_whitespace=True)
    control: str
    answers: dict[str, str] = Field(default_factory=dict)
    note: str = ""


class CancelRunResponse(Schema):
    run: str
    result: Literal["cancelled", "already_cancelled"]


class RetryRunResponse(Schema):
    run: str


class RunDetailResponse(Schema):
    # The run's work item; None for a run about no work item.
    subject: dict[str, str] | None
    run: RunResponse
    # The runs that this run started and that the caller can see, oldest first.
    started: list[StartedRun]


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
    app: str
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


class DashboardRun(Schema):
    app: str
    run: str
    kind: str
    state: RunState
    subject_type: str | None
    subject_id: str | None
    subject_key: str | None
    updated_at: datetime
    parked_at: datetime | None
    request_label: str | None
    artifact_title: str | None
    presentation: str | None
    request_url: str | None
    failure: str | None


class DashboardSection(Schema):
    total: int
    rows: list[DashboardRun]


class DashboardOverview(Schema):
    needs_you: DashboardSection
    running: DashboardSection
    failed: DashboardSection
    last_finished_at: datetime | None
    last_failed_at: datetime | None


class ScheduledRow(Schema):
    id: int
    key: str


class RowWithEmptyNeeds(ScheduledRow):
    needs: list[str]


class RowNotChecked(ScheduledRow):
    reason: str


class ScheduledRows(Schema):
    """What a tick of a workflow on a record did with each row: its event ``rows``. A
    row is not checked when Druks could not read the head of its repository."""

    started: list[ScheduledRow]
    empty_needs: list[RowWithEmptyNeeds]
    up_to_date: list[ScheduledRow]
    not_checked: list[RowNotChecked]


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
    app: str
    kind: str
    cron: str | None
    default_cron: str
    enabled: bool
    timezone: str
    next_run_at: datetime | None
    runs: list[ScheduledRun]


class DashboardSchedules(Schema):
    rows: list[DashboardSchedule]


class ArtifactContent(Schema):
    # A call's renderable output, served to the in-app review so it can show the
    # plan (or other markdown) beside its controls.
    kind: str
    title: str
    content: str


class WorkflowFiles(Schema):
    """The Workflows page, and the operations that its forms call: a Workflow file belongs
    to no app, so no app lists them."""

    page: Page
    operations: list[Operation]
