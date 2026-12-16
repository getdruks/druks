from datetime import datetime
from typing import Literal

from pydantic import AliasPath, BaseModel, ConfigDict, Field, JsonValue

from druks.apps.schemas import Operation
from druks.chat.schemas import ReminderResponse
from druks.durable.enums import RunState
from druks.durable.schemas import RunResponse
from druks.schedules.schemas import ScheduleResponse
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


class DashboardRun(Schema):
    app: str | None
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


class DashboardQuestion(Schema):
    """A question that an agent asked in a web chat of the caller, which no answer closed."""

    id: str
    conversation: str
    title: str
    # The name of the agent. It is empty for the Bot.
    agent: str
    question: str
    asked_at: datetime


class DashboardOverview(Schema):
    needs_you: DashboardSection
    questions: list[DashboardQuestion]
    running: DashboardSection
    failed: DashboardSection
    last_finished_at: datetime | None
    last_failed_at: datetime | None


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

    # The name of the agent of the chat. It is empty for the Bot.
    agent: str = Field(default="", validation_alias=AliasPath("conversation", "agent", "name"))
    timezone: str = Field(validation_alias=AliasPath("account", "local_timezone"))
    next_run_at: datetime | None = None
    is_enabled: bool = False
    runs: list[ScheduledRun] = []


class DashboardReminder(ReminderResponse):
    """A reminder of the caller. Its cron is empty when it sends once."""

    agent: str = Field(default="", validation_alias=AliasPath("conversation", "agent", "name"))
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


class WorkflowRun(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    state: RunState
    created_at: datetime
    updated_at: datetime
    failure: str | None
    # The words of the question that the run waits on.
    request_label: str | None = Field(
        default=None, validation_alias=AliasPath("input_request", "label")
    )
    username: str = Field(validation_alias=AliasPath("account", "username"))
    # The chat whose agent started the run.
    conversation_id: str | None


class WorkflowRow(Schema):
    """A workflow of the Workflows page. ``manifest`` is its Workflow file as the check read
    it, with the keys of the file. ``state`` is the state of ``folder.list_files``.
    ``question`` is the run that waits for the answer of the caller."""

    file: str | None
    state: str
    manifest: dict
    schedule: str | None
    is_paused: bool
    agent: str
    runs: list[WorkflowRun]
    question: str | None


class WorkflowList(Schema):
    workflows: list[WorkflowRow]
    # Each invalid file that names no workflow that Druks runs.
    invalid: list[str]


class WorkflowDetail(WorkflowRow):
    """The page of one workflow. ``start`` holds the form that starts it, and is empty when
    it does not run on demand. ``inputs`` holds the value of the first input of each run
    that has one, and ``costs`` the cost of each run. The ``week_`` fields count the runs
    of the last 7 days."""

    start: Page | None
    operations: list[Operation]
    sign_ins: dict[str, str]
    changed_at: datetime | None
    next_runs: list[datetime]
    inputs: dict[str, JsonValue]
    costs: dict[str, float]
    week_runs: int
    week_cost: float
    week_people: int


class WorkflowProblem(Schema):
    line: int | None
    message: str


class WorkflowCheck(Schema):
    problems: list[WorkflowProblem]
    manifest: dict | None
