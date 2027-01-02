from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AliasPath,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializeAsAny,
    StringConstraints,
)

from druks.schemas import Schema

from .enums import ACTIVE_STATES, AgentCallStatus, RunState

if TYPE_CHECKING:
    from druks.catalog.records import WorkflowRecord

    from .models import Run


class TokenUsage(Schema):
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    cache_creation_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int


def get_display_label(kind: str) -> str:
    # "software_factory.build" → "Build", "implement" → "Implement", and the Workflow file
    # "osv-scan-dependencies" → "Osv scan dependencies".
    return kind.rsplit(".", 1)[-1].replace("_", " ").replace("-", " ").capitalize()


# A display name that validation makes from the kind or the agent that it names.
DisplayLabel = Annotated[str, AfterValidator(get_display_label)]


class AgentCallResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    # Which agent made this call ("scope", "implement") — the timeline's row label.
    agent: str
    label: DisplayLabel = Field(validation_alias="agent")
    # Null identifies an installation API-key charge.
    account_username: str | None = Field(
        default=None, validation_alias=AliasPath("subscription", "account", "username")
    )
    status: AgentCallStatus = Field(validation_alias="live_status")
    # started_at + finished_at are the facts. The client derives elapsed (a live
    # tick off started_at while running). Nothing here churns between polls.
    started_at: datetime
    finished_at: datetime | None = None
    last_error: str | None = None
    cost_usd: float | None = None
    tokens: TokenUsage | None = Field(default=None, validation_alias="token_usage")


class ArtifactFile(Schema):
    name: str
    size_bytes: int
    updated_at: datetime


class ArtifactDescriptor(Schema):
    # A call's renderable output (a plan's markdown), rendered by kind — distinct
    # from the raw files. ``name`` is its file in the call directory, downloadable
    # from the transcript files route like any other. GET /api/artifacts/{id} gives its
    # content.
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    title: str
    name: str = Field(validation_alias="path")


class AgentCallFiles(Schema):
    # A call's on-disk artifacts by role (prompt / response / stdout / stderr /
    # metadata / manifest). Each carries its file name. The client composes the
    # download URL from the transcript route it fetched this listing from.
    prompt: ArtifactFile | None = None
    stdout: ArtifactFile | None = None
    stderr: ArtifactFile | None = None
    response: ArtifactFile | None = None
    metadata: ArtifactFile | None = None
    # The capability manifest for the call: model, harness, MCP availability,
    # delivered skills — presence only, never a secret value.
    manifest: ArtifactFile | None = None
    # The call's renderable output, rendered by kind. It is None unless the call produced one.
    artifact: ArtifactDescriptor | None = None


class RunResponse(Schema):
    id: str
    # The app that declares the run's kind, or None for a Workflow file. A subject's timeline
    # lists the runs of every app.
    app: str | None
    # The durable kind ("software_factory.build"). ``label`` is the name of its workflow
    # for a person ("Build").
    kind: str
    label: str
    retry_from: str | None = None
    state: RunState
    failure: str | None = None
    gate: str | None = None
    # The structured ask the parked run declared at ``Gate.wait(input_request=…)`` —
    # set while the run is PARKED, cleared on resume. Presence = "needs you".
    input_request: dict | None = None
    # The task in words that the run does, and the item that the task is for.
    task: str | None = None
    item: str | None = None
    created_at: datetime
    updated_at: datetime
    account_username: str
    agent_calls: list[AgentCallResponse] = Field(default_factory=list)

    @classmethod
    def from_run(cls, run: "Run", workflow: "WorkflowRecord") -> Self:
        """``run`` with the facts of ``workflow``, which the release declares."""
        return cls(
            id=run.id,
            app=workflow.app,
            kind=run.kind,
            label=workflow.label,
            retry_from=run.retry_from,
            state=run.state,
            failure=run.failure_message,
            gate=run.input_gate if run.is_parked else None,
            input_request=run.open_request,
            created_at=run.created_at,
            updated_at=run.updated_at,
            account_username=run.account.username,
            agent_calls=[AgentCallResponse.model_validate(call) for call in run.agent_calls],
        )


class ActiveRunResponse(Schema):
    # A run that still works or waits, with what it does now.
    id: str
    label: str
    state: RunState
    subject_key: str | None
    # A running run names its step: the agent call that runs, and the phase it pushed.
    agent_label: DisplayLabel | None
    phase: str | None
    phase_ends_at: datetime | None


class WorkflowStart(Schema):
    """The answer of the start of a workflow of an App file or a Workflow file: the id of
    the run, and the sentence that the page shows."""

    id: str
    message: str


# A subject id is a string wherever it is read — the URL segment, the DBOS
# attribute, the dedup key. The row behind one is keyed by an integer. SubjectId
# takes either and is always a string.
SubjectId = Annotated[str, BeforeValidator(str)]

# The one line a board row and a detail page show a subject as. Validation rejects
# a blank one rather than render it.
SubjectKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SubjectSummary(Schema):
    # The header the platform shows a subject under. ``id`` keys its status,
    # timeline and detail URL. ``key`` is its name. ``from_attributes`` builds it
    # straight off the subject. An app with its own frontend subclasses it.
    model_config = ConfigDict(from_attributes=True)

    id: SubjectId
    key: SubjectKey


class SubjectStatus(Schema):
    # The subject's lifecycle status for the dashboard lane. The read side derives
    # it and never stores it. ``state`` is the state of the status run of the
    # subject. It is None when the subject has none. Everything else is a fact the
    # app's UI renders its own copy from. The platform ships no prose.
    state: RunState | None = None
    # The status run's id — identity, so that an app page can name it in a block
    # (GateControls) without reaching for the platform's own read side.
    run: str | None = None
    # The status run's kind and, while running, its latest agent call's agent.
    kind: str | None = None
    agent: str | None = None
    # The label of the workflow of the status run.
    label: str | None = None
    # Whether the caller can start this failed workflow again.
    can_retry: bool = False
    # A parked run's gate identity. The app's UI maps it to its own words. The
    # ask's content rides the timeline's ``input_request``.
    gate: str | None = None
    is_approval: bool = Field(False, exclude_if=lambda value: not value)
    waiting_for: str | None = Field(None, exclude_if=lambda value: not value)
    # ast-grep-ignore: rule-2 -- False reports a rejection. None means no answer.
    approved: bool | None = Field(None, exclude_if=lambda value: value is None)
    # The status run's message: a crash's error, or the reason the operator typed
    # at cancel. It is a message, not a state. Read ``state`` to tell failed from
    # cancelled. ``reason`` is its machine-readable classification
    # (``gate_timeout``): an unanswered gate, not a crash.
    failure: str | None = None
    reason: str | None = None
    # When Druks last picked this subject up, and whose work it is. A subject with
    # a row of its own keeps these in its own columns. One that is identity alone
    # has only the status run, which is what everything above already comes from.
    triggered_at: datetime | None = None
    # The last update of a finished, failed, cancelled or orphaned run.
    finished_at: datetime | None = None
    account_username: str | None = None
    # The status run's live phase while it runs: a start-up step, a wait, a script
    # step, or the agent at work. The shell supplies the words. A timed phase carries
    # the time when it ends separately.
    phase: str | None = None
    phase_ends_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def is_parked(self) -> bool:
        return self.state == RunState.PARKED

    @property
    def is_running(self) -> bool:
        return self.state == RunState.RUNNING

    @property
    def is_failed(self) -> bool:
        return self.state == RunState.FAILED


class SubjectRow(Schema):
    summary: SerializeAsAny[SubjectSummary]
    status: SubjectStatus


class SubjectList(Schema):
    rows: list[SubjectRow] = Field(default_factory=list)


class SubjectResponse(Schema):
    summary: SerializeAsAny[SubjectSummary]
    status: SubjectStatus
    # The subject's runs, oldest first, each with its agent calls — the timeline.
    timeline: list[RunResponse] = Field(default_factory=list)


class TranscriptChunk(Schema):
    call_id: str
    stream: Literal["stdout", "stderr"]
    offset: int
    next_offset: int
    eof: bool
    text: str


class TextSlice(Schema):
    # One bounded UTF-8-safe cut of an on-disk text file. Offsets are byte
    # positions. has_earlier marks content before this slice.
    offset: int
    next_offset: int
    eof: bool
    has_earlier: bool
    text: str
