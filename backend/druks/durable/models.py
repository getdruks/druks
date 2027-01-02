import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import sqlalchemy
from dbos import EnqueueOptions
from dbos import error as dbos_error
from pydantic import JsonValue
from pydantic_core import to_jsonable_python
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    RowMapping,
    Select,
    String,
    func,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSON, JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    Mapped,
    aliased,
    column_property,
    mapped_column,
    relationship,
    selectinload,
    undefer,
)
from uuid_utils import uuid7

from druks import registry
from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.catalog.enums import ReleaseState
from druks.catalog.models import Release, ReleaseFile
from druks.chat.constants import POST_CANCEL_WORKFLOW
from druks.core.models import Uuid7Pk
from druks.database import get_session
from druks.durable import engine
from druks.durable.constants import (
    ANSWER_CLAIM_KEY,
    ANSWER_CLAIM_SECONDS,
    CALLED_INPUT_KEY,
    CONTINUED_FAILURE,
    CREDIT_WAIT_PHASE,
    FILE_CHANGED_FAILURE,
    NOTIFICATIONS_QUEUE,
    REPLACED_FAILURE,
    RETRY_DAYS,
    RUN_QUEUE,
    STEP_CHANGED_WORKFLOW,
    SUBJECT_RUN_QUEUE,
    TASK_LENGTH,
    TASK_QUEUE,
)
from druks.durable.dbos_state import (
    WorkflowStatus,
    event_expression,
    operation_outputs,
    retry_chain,
    subject_filter,
    workflow_status,
)
from druks.durable.engine import _step_engine, enqueue_in_transaction
from druks.durable.enums import (
    ACTIVE_STATES,
    OPEN_STATES,
    STOPPED_STATES,
    TERMINAL_STATES,
    AgentCallStatus,
    FailureKind,
    RunState,
    WorkflowEvent,
)
from druks.durable.exceptions import (
    AgentCallNotFound,
    ArtifactContentMissing,
    ContinueRefusedError,
    DefinitionError,
    RunOverlapError,
)
from druks.durable.schemas import get_display_label
from druks.events.models import Event
from druks.harnesses.artifacts import normalize_token_usage
from druks.harnesses.exceptions import (
    HarnessRateLimitError,
    HarnessUsageLimitError,
)
from druks.models import Base
from druks.notifications.constants import CLOSE_WORKFLOW, REFRESH_STATUS_WORKFLOW
from druks.redis import get_client
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.signals import publish
from druks.tracing import record_gate_wait
from druks.usage.models import UsageScrape

if TYPE_CHECKING:
    from druks.catalog.records import WorkflowRecord
    from druks.sandbox.datastructures import AgentResult
    from druks.schedules.models import Schedule
    from druks.workflows import Workflow


# A run reads each value of its DBOS row with a subquery on this alias. On the bare table,
# SQLAlchemy takes the subquery for a part of the join of Run.join_status().
_run_status = aliased(WorkflowStatus)


class Run(Base):
    __tablename__ = "durable_runs"
    __table_args__ = (
        Index(
            "durable_runs_conversation_idx",
            "conversation_id",
            postgresql_where=sqlalchemy.text("conversation_id IS NOT NULL"),
        ),
        Index(
            "durable_runs_schedule_idx",
            "schedule_id",
            sqlalchemy.text("created_at DESC"),
            postgresql_where=sqlalchemy.text("schedule_id IS NOT NULL"),
        ),
    )

    # The DBOS workflow id. Workflow.start() mints it so that row and run share one identity.
    id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str]
    # The parked gate's recv topic — which gate, for example "review_plan". Presence ⇒ PARKED.
    # The DBOS routing key. Gate.wait() sets it to the gate's pinned ``name``.
    input_gate: Mapped[str | None] = mapped_column(default=None)
    # The structured ask that the gate declared at Gate.wait(input_request=…). It is the
    # app's opaque payload. The read side shows it. A resume clears it with input_gate.
    input_request: Mapped[dict | None] = mapped_column(JSONB, default=None)
    # When the run last asked for input — a historical fact (input_gate says
    # whether it is still waiting), and the one transition DBOS does not stamp.
    input_requested_at: Mapped[datetime | None] = mapped_column(default=None)
    # When that ask expires. Then a worker that runs the workflow fails the run
    # with GateTimeout.
    input_expires_at: Mapped[datetime | None] = mapped_column(default=None)
    # The receipt: the input_requested_at stamp an answer last resumed.
    answer_parked_at: Mapped[datetime | None] = mapped_column(default=None)
    failure: Mapped[str | None] = mapped_column(default=None)
    # The stopping error's stable code — FatalError's or a classified harness
    # failure's. With it, read-sides tell a gate timeout or a provider outage from
    # a crash without parsing `failure`. Empty/None for a crash.
    failure_code: Mapped[str | None] = mapped_column(default=None)
    # The FailureKind of the error that stopped the run. None for a run that failed before
    # Druks recorded the kind.
    failure_kind: Mapped[str | None] = mapped_column(default=None)
    # The arguments that start() built: the input of the body, and the reserved names that
    # Druks adds to it. None for the run of a cron, which no start() made.
    #
    # The columns are JSON and not JSONB. JSONB changes the order of the keys, which a page
    # shows, and it refuses a text that holds a NUL character.
    input: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), default=None)
    # What the body returned. None for a run that returned nothing, and for one that did not
    # finish. It can be long and few readers need it, so each of them asks for it.
    result: Mapped[JsonValue | None] = mapped_column(
        JSON(none_as_null=True), default=None, deferred=True
    )
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    # Derived, never stored: DBOS owns whether the workflow is live. Every
    # SELECT (session.get() on a not-yet-loaded instance included) computes it
    # fresh. An already-loaded instance keeps what it read until its session expires it.
    # Read-only. An operator ends a run through cancel().
    state: Mapped[str] = column_property(
        # The subquery of a run with no workflow row gives no value.
        func.coalesce(
            _run_status.select_for_run(id, _run_status.get_run_state(input_gate)),
            RunState.ORPHANED.value,
        ).label("state")
    )
    # How the subject showed itself when this run started. Each SELECT of the row reads
    # it. Every event that the run writes then names it without a second lookup.
    subject_key: Mapped[str | None] = column_property(
        _run_status.select_for_run(id, _run_status.subject_key).label("subject_key")
    )
    # Only queries use these four, so a load of a run leaves them out.
    subject_app: Mapped[str | None] = column_property(
        _run_status.select_for_run(id, _run_status.subject_app).label("subject_app"),
        deferred=True,
    )
    subject_type: Mapped[str | None] = column_property(
        _run_status.select_for_run(id, _run_status.subject_type).label("subject_type"),
        deferred=True,
    )
    subject_id: Mapped[str | None] = column_property(
        _run_status.select_for_run(id, _run_status.subject_id).label("subject_id"),
        deferred=True,
    )
    is_dequeued: Mapped[bool] = column_property(
        func.coalesce(
            _run_status.select_for_run(id, _run_status.is_dequeued), sqlalchemy.false()
        ).label("is_dequeued"),
        deferred=True,
    )
    # The run this one was retried from; DBOS records it when it forks.
    retry_from: Mapped[str | None] = column_property(
        _run_status.select_for_run(id, _run_status.forked_from)
    )
    # The step that the run last pushed with set_run_phase, and when a timed one ends.
    # A run keeps its last phase after it stops running.
    phase: Mapped[str | None] = column_property(event_expression(id, "phase"))
    phase_ends_at: Mapped[datetime | None] = column_property(
        sqlalchemy.cast(event_expression(id, "phase_ends_at"), sqlalchemy.DateTime(timezone=True))
    )
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    account: Mapped[Account] = relationship(lazy="joined", foreign_keys=[account_id])
    # The release that the run started on. None for a run from before releases held files. It
    # is no foreign key, because the run keeps it after Druks removed the release.
    release_id: Mapped[str | None] = mapped_column(default=None)
    # The chat conversation whose tool call started the run, or the conversation that
    # Druks made for a run that no chat started. Druks tells it how the run ended,
    # whether or not the run waited for an answer. This key closes a cycle
    # through files and agent calls. create_all adds it after the tables.
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "chat_conversations.id",
            ondelete="SET NULL",
            use_alter=True,
            name="durable_runs_conversation_id_fkey",
        )
    )
    # Stopping a schedule must not erase the origin of its runs.
    schedule_id: Mapped[str | None] = mapped_column(default=None)
    # The schedules package imports this one, so the relationship refers to Schedule by name.
    # A reader loads it with ``session.refresh(run, ["schedule"])``.
    schedule: Mapped["Schedule | None"] = relationship(
        "Schedule", primaryjoin="foreign(Run.schedule_id) == Schedule.id", viewonly=True
    )
    schedule_item: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    started_by: Mapped[str | None] = column_property(
        _run_status.select_for_run(id, _run_status.get_started_by(schedule_id))
    )
    # The run's agent calls in execution order. Druks never lazy-loads them. The reads
    # that hand a row to the status or the timeline eager-load them in one query.
    agent_calls: Mapped[list["AgentCall"]] = relationship(
        back_populates="run", order_by="AgentCall.created_at, AgentCall.id", lazy="raise"
    )

    @staticmethod
    def _get_last_change(
        created_at: sqlalchemy.ColumnElement,
        input_requested_at: sqlalchemy.ColumnElement,
        written_at: sqlalchemy.ColumnElement,
    ) -> sqlalchemy.ColumnElement:
        """When a run last changed: the newest of its creation, its parked ask and the
        status write of DBOS."""
        return func.greatest(created_at, input_requested_at, written_at).label("updated_at")

    updated_at: Mapped[datetime] = column_property(
        _get_last_change(
            created_at, input_requested_at, _run_status.select_for_run(id, _run_status.written_at)
        )
    )

    @classmethod
    def join_status(cls) -> "type[Run]":
        """``Run`` for a query of many runs. It reads the DBOS row of each run once, with a
        join, and takes the values below from that row. On ``Run`` itself each value is a
        subquery of its own."""
        runs = (
            select(
                cls.__table__,
                WorkflowStatus.subject_app.label("subject_app"),
                WorkflowStatus.subject_type.label("subject_type"),
                WorkflowStatus.subject_id.label("subject_id"),
                WorkflowStatus.subject_key.label("subject_key"),
                WorkflowStatus.is_dequeued.label("is_dequeued"),
                WorkflowStatus.get_run_state(cls.input_gate).label("state"),
                cls._get_last_change(
                    cls.created_at, cls.input_requested_at, WorkflowStatus.written_at
                ),
            )
            # An orphaned run has no row.
            .outerjoin_from(cls, WorkflowStatus, WorkflowStatus.workflow_uuid == cls.id)
            .subquery()
        )
        return aliased(cls, runs, adapt_on_names=True)

    @property
    def is_active(self) -> bool:
        return self.state in {state.value for state in ACTIVE_STATES}

    @property
    def is_parked(self) -> bool:
        return self.state == RunState.PARKED.value

    @property
    def is_running(self) -> bool:
        return self.state == RunState.RUNNING.value

    @property
    def is_replaced(self) -> bool:
        """Whether Druks cancelled this run because a newer run took its place."""
        return self.state == RunState.CANCELLED.value and self.failure == REPLACED_FAILURE

    @property
    def answer_claim(self) -> str:
        """The key in Redis of the one answer that the round of this run's question takes."""
        return ANSWER_CLAIM_KEY.format(run=self.id, parked_at=self.input_requested_at.isoformat())

    @property
    def open_request(self) -> dict | None:
        """The question that the run waits on. A run that failed before its body ran keeps
        ``input_request``."""
        return self.input_request if self.is_parked else None

    @property
    def is_called(self) -> bool:
        """Whether a ``uses`` step of another run started this one and takes its outputs. A
        start with no wait for its result, such as a listener, has no mark."""
        return bool(self.input and self.input.get(CALLED_INPUT_KEY))

    async def get_label(self) -> str:
        """The name of this run's workflow for a person. A run that no release describes
        keeps the words of its kind."""
        workflow = await Catalog.for_run(self.session, self)
        return workflow.label if workflow else get_display_label(self.kind)

    @property
    def failure_message(self) -> str | None:
        # A crash leaves failure None by design. The terminal call's captured
        # error is then the run's real reason.
        if self.failure:
            return self.failure
        if self.state == RunState.FAILED.value and self.agent_calls:
            return self.agent_calls[-1].last_error

    @property
    def live_phase(self) -> str | None:
        if self.is_running:
            return self.phase

    @property
    def live_phase_ends_at(self) -> datetime | None:
        if self.live_phase and self.phase_ends_at and self.phase_ends_at > datetime.now(UTC):
            return self.phase_ends_at

    @property
    def running_agent(self) -> str | None:
        agents = [call.agent for call in self.agent_calls if not call.finished_at]
        if agents:
            return agents[-1]

    @classmethod
    async def create_row(
        cls,
        session: AsyncSession,
        *,
        workflow_id: str,
        kind: str,
        account_id: str,
        input: dict | None,
        conversation_id: str | None = None,
        schedule_id: str | None = None,
        schedule_item: dict | None = None,
        release_id: str | None = None,
    ) -> None:
        # Idempotent: a scheduled run creates its row inside the (replayable) body.
        # A start that races its own retry must not double-insert.
        await session.execute(
            pg_insert(cls)
            .values(
                id=workflow_id,
                kind=kind,
                account_id=account_id,
                # A body can take NaN, and JSON has none.
                input=to_jsonable_python(input, inf_nan_mode="null"),
                conversation_id=conversation_id,
                schedule_id=schedule_id,
                schedule_item=schedule_item,
                release_id=release_id,
            )
            .on_conflict_do_nothing()
        )

    @classmethod
    async def list_for_subject(
        cls,
        session: AsyncSession,
        subject_app: str,
        subject_type: str,
        subject_id: str,
        kind: str | None = None,
        *,
        workflows: "Sequence[type[Workflow] | WorkflowRecord] | None" = None,
        include_calls: bool = False,
        is_active: bool = False,
        limit: int | None = None,
    ) -> list["Run"]:
        # Every run about this subject, newest first. Workflow.start() stamps the subject
        # on each run. A subject's lifecycle spans many runs. Its status is theirs
        # aggregated. The order is by start, not by last touch. Which run began most
        # recently never changes. updated_at moves and can lift an older run over a newer
        # one. created_at holds whole seconds. The uuid7 id settles runs that started
        # within the same second. ``kind`` narrows to one workflow's runs, ``workflows``
        # to the runs of those workflows, ``is_active`` to the runs that still work or
        # wait, and ``limit`` to the newest runs.
        statement = (
            select(cls)
            .where(subject_filter(cls.id, subject_app, subject_type, subject_id))
            .order_by(cls.created_at.desc(), cls.id.desc())
        )
        if kind:
            statement = statement.where(cls.kind == kind)
        # ast-grep-ignore: rule-2 -- An empty list permits no workflow. None permits all.
        if workflows is not None:
            statement = statement.where(cls.is_run_of(workflows))
        if is_active:
            statement = statement.where(cls.state.in_([state.value for state in ACTIVE_STATES]))
        if include_calls:
            statement = statement.options(selectinload(cls.agent_calls))
        return list(await session.scalars(statement.limit(limit)))

    @classmethod
    async def list_inputs(cls, session: AsyncSession, run_ids: Sequence[str]) -> dict[str, dict]:
        """The input of each run that a start() made, by run id."""
        rows = await session.execute(
            select(cls.id, cls.input).where(cls.id.in_(run_ids), cls.input.is_not(None))
        )
        return dict(rows.all())

    @classmethod
    async def list_results(
        cls, session: AsyncSession, run_ids: Sequence[str]
    ) -> dict[str, JsonValue]:
        """What each run returned, by run id. A run that returned nothing has no entry."""
        rows = await session.execute(
            select(cls.id, cls.result).where(cls.id.in_(run_ids), cls.result.is_not(None))
        )
        return dict(rows.all())

    @classmethod
    async def wait_for_end(cls, session: AsyncSession, run_id: str) -> "Run":
        """Wait until the run ends, and return it with its result. Each read commits
        ``session``, so the wait holds no connection."""
        while True:
            run = await session.scalar(
                select(cls)
                .where(cls.id == run_id)
                .options(undefer(cls.result))
                .execution_options(populate_existing=True)
            )
            await session.commit()
            if run.state in TERMINAL_STATES:
                return run
            # Nothing tells another process that a run ended. DBOS reads each second too.
            await asyncio.sleep(1)

    @classmethod
    async def list_stale_parked(cls, session: AsyncSession) -> list["Run"]:
        """The runs that are still parked one hour after their ask expired. A worker
        fails a run when its ask expires. No worker runs these runs."""
        an_hour_ago = Base.utc_now() - timedelta(hours=1)
        return list(
            await session.scalars(
                select(cls).where(
                    cls.state == RunState.PARKED.value, cls.input_expires_at < an_hour_ago
                )
            )
        )

    @classmethod
    async def list_active(cls, session: AsyncSession, kinds: Sequence[str]) -> list["Run"]:
        """The runs of the workflows ``kinds`` that still work or wait, of every account,
        oldest first, as the database holds them now."""
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.kind.in_(kinds),
                    cls.state.in_([state.value for state in ACTIVE_STATES]),
                )
                .order_by(cls.created_at, cls.id)
                .execution_options(populate_existing=True)
            )
        )

    @classmethod
    async def list_active_for_conversation(
        cls, session: AsyncSession, conversation_id: str
    ) -> list["Run"]:
        """The runs of the conversation that still work or wait, oldest first, each
        with its agent calls: the runs that it started, and the run that Druks made
        it for."""
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.conversation_id == conversation_id,
                    cls.state.in_([state.value for state in ACTIVE_STATES]),
                )
                .order_by(cls.created_at, cls.id)
                .options(selectinload(cls.agent_calls))
            )
        )

    @classmethod
    async def list_for_agent(
        cls,
        session: AsyncSession,
        agent_id: str,
        *,
        account: Account,
        workflows: "Sequence[type[Workflow] | WorkflowRecord]",
        waiting: bool = False,
    ) -> list["Run"]:
        """The visible runs in this agent's chats, optionally only those that need an answer."""
        # The chat models import the durable package. This import cannot be at the top.
        from druks.chat.models import Conversation  # noqa: PLC0415

        catalog = await Catalog.current(session)
        statement = (
            select(cls)
            .join(Conversation, Conversation.id == cls.conversation_id)
            .where(
                Conversation.agent_id == agent_id,
                Conversation.is_active,
                cls.is_run_of(workflows),
                cls.is_visible_to(account, catalog),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
            .options(selectinload(cls.agent_calls))
        )
        if waiting:
            open_runs = cls.get_open_subjects(
                catalog, workflows=workflows, include_subjectless=True, account=account
            )
            open_runs = open_runs.with_only_columns(open_runs.selected_columns.run_id).order_by(
                None
            )
            statement = statement.where(
                cls.id.in_(open_runs), cls.needs_answer_from(account, catalog)
            )
        return list(await session.scalars(statement))

    @classmethod
    def needs_answer_from(cls, account: Account, catalog: Catalog) -> sqlalchemy.ColumnElement:
        """The waiting rule of the Inbox, including unattended work of the default account."""
        return sqlalchemy.and_(
            cls.state == RunState.PARKED,
            cls.input_requested_at.is_not(None),
            cls.is_question_for(account, cls.input_request, catalog),
        )

    @classmethod
    def is_question_for(
        cls, account: Account, request: sqlalchemy.ColumnElement, catalog: Catalog
    ) -> sqlalchemy.ColumnElement:
        """The same audience sees the question before and after the answer."""
        approver = request["approver"].as_string()
        return sqlalchemy.and_(
            cls.is_visible_to(account, catalog),
            request["presentation"].as_string() != "",
            sqlalchemy.case(
                (approver.is_not(None), approver == account.username),
                else_=cls.is_owned_by(account),
            ),
        )

    @classmethod
    def select_answers(
        cls,
        account: Account,
        workflows: "Sequence[type[Workflow] | WorkflowRecord]",
        catalog: Catalog,
        *,
        before: tuple[datetime, str] | None,
        limit: int | None,
    ) -> Select:
        """Match each answer to its own question. A workflow can ask again at the same gate."""
        question = aliased(Event)
        request = question.payload["input_request"]
        asked_at = question.payload["input_requested_at"].astext
        result = Event.payload["result"]
        # Events have whole-second times. Their ids must sort numerically beside notice ids.
        answer_id = func.lpad(Event.id.cast(String), 20, "0")
        moment = asked_at.cast(sqlalchemy.DateTime(timezone=True))
        statement = (
            select(
                answer_id.label("id"),
                cls.id.label("run"),
                cls.kind,
                question.subject_app,
                question.subject_type,
                question.subject_id,
                question.subject_key,
                moment.label("asked_at"),
                request.label("ask"),
                Artifact.id.label("artifact_id"),
                Artifact.title.label("artifact_title"),
                Event.created_at.label("done_at"),
                func.nullif(result["answered_by"].astext, "").label("username"),
                result["action"].astext.label("action"),
                func.nullif(result["note"].astext, "").label("note"),
                result["answers"].label("answers"),
                result["changed_fields"].label("changed_fields"),
            )
            .select_from(cls)
            .join(question, question.payload["run"].astext == cls.id)
            .join(
                Event,
                sqlalchemy.and_(
                    Event.payload["run"].astext == cls.id,
                    Event.payload["input_requested_at"].astext == asked_at,
                ),
            )
            .outerjoin(Artifact, Artifact.id == request["artifact_id"].astext)
            .where(
                cls.is_run_of(workflows),
                question.type == WorkflowEvent.PARKED,
                Event.type == WorkflowEvent.RUNNING,
                Event.payload.has_key("result"),
                cls.is_question_for(account, request, catalog),
            )
        )

        if before:
            statement = statement.where(tuple_(Event.created_at, answer_id) < before)
        return statement.order_by(Event.created_at.desc(), answer_id.desc()).limit(limit)

    @classmethod
    def is_run_of(
        cls, workflows: "Sequence[type[Workflow] | WorkflowRecord]"
    ) -> sqlalchemy.ColumnElement:
        """Whether the run is a run of one of ``workflows``."""
        return cls.kind.in_([workflow.kind for workflow in workflows])

    @classmethod
    def is_owned_by(cls, account: Account) -> sqlalchemy.ColumnElement:
        """Whether the run is the run of ``account``, or a run of the default account,
        which belongs to every operator. A run that starts with no operator takes the
        default account, which can be a service account that nobody signs in as."""
        return cls.account_id.in_(
            select(Account.id).where((Account.id == account.id) | Account.is_default)
        )

    @classmethod
    def order_by_latest(cls) -> tuple[sqlalchemy.ColumnElement, ...]:
        """The order of the runs of a workflow on one subject, in which the first one speaks
        for the subject: the run that DBOS dequeued, else the newest run."""
        return cls.is_dequeued.desc(), cls.created_at.desc(), cls.id.desc()

    @classmethod
    async def get_latest_for_subject(
        cls,
        session: AsyncSession,
        subject_app: str,
        subject_type: str,
        subject_id: str,
        kind: str | None = None,
        *,
        gate: str | None = None,
        state: RunState | None = None,
    ) -> "Run | None":
        """The run that speaks for the subject: the run that DBOS dequeued, else the
        newest run. A Python workflow holds at most one active run per subject (queue
        dedup), so its newest run speaks. A workflow whose runs wait in line holds one
        going run, and newer runs that wait or were replaced. ``gate`` narrows to the
        run parked on that gate, and ``state`` to the runs in that state."""
        statement = (
            select(cls)
            .where(subject_filter(cls.id, subject_app, subject_type, subject_id))
            .order_by(*cls.order_by_latest())
            .limit(1)
            .options(selectinload(cls.agent_calls))
        )
        if kind:
            statement = statement.where(cls.kind == kind)
        if gate:
            statement = statement.where(cls.input_gate == gate, cls.state == RunState.PARKED.value)
        if state:
            statement = statement.where(cls.state == state.value)
        return (await session.scalars(statement)).first()

    @classmethod
    async def get_status_runs_for_subjects(
        cls,
        session: AsyncSession,
        identities: list[tuple[str, str, str]],
        *,
        workflows: "Sequence[type[Workflow] | WorkflowRecord]",
        account: Account | None,
    ) -> dict[tuple[str, str, str], tuple["Run", bool]]:
        """Each status run and whether it needs this reader, keyed by
        ``(subject_app, subject_type, subject_id)``. Agent calls come with it. The status
        read needs the latest agent of every running row.

        ``get_status_runs`` picks the run that gives the subject its status."""
        catalog = await Catalog.current(session)
        status_runs = cls.get_status_runs(workflows, account, catalog, identities=identities)
        identity = (
            status_runs.c.subject_app,
            status_runs.c.subject_type,
            status_runs.c.subject_id,
        )
        statement = (
            select(*identity, cls, status_runs.c.needs_answer)
            .join_from(cls, status_runs, status_runs.c.run_id == cls.id)
            .options(selectinload(cls.agent_calls))
        )
        rows = await session.execute(statement)
        return {
            (subject_app, subject_type, subject_id): (run, needs_answer)
            for subject_app, subject_type, subject_id, run, needs_answer in rows
        }

    @staticmethod
    async def approval_answers(session: AsyncSession, runs: Iterable["Run"]) -> dict[str, bool]:
        """Last recorded approval decision on each finished run, if it has one."""
        ids = [run.id for run in runs if run.state == RunState.FINISHED and run.answer_parked_at]
        if not ids:
            return {}
        # The events have an index on the subject and none on the run.
        subjects = await session.execute(
            select(Run.subject_app, Run.subject_type, Run.subject_id)
            .where(Run.id.in_(ids))
            .distinct()
        )
        run_id = Event.payload["run"].astext
        result = Event.payload["result"]
        statement = (
            select(run_id, result["action"].astext, result["changed_fields"])
            .where(
                sqlalchemy.tuple_(Event.subject_app, Event.subject_type, Event.subject_id).in_(
                    subjects.tuples().all()
                ),
                Event.type == WorkflowEvent.RUNNING,
                run_id.in_(ids),
                Event.payload.has_key("approves"),
            )
            .distinct(run_id)
            .order_by(run_id, Event.id.desc())
        )
        return {
            key: action == "continue"
            for key, action, changes in await session.execute(statement)
            if action in ("continue", "stop") and not changes
        }

    @classmethod
    async def list_retryable_ids(
        cls, session: AsyncSession, runs: Iterable["Run"], account: Account | None
    ) -> set[str]:
        """The ids of the failed runs among ``runs`` that ``account`` can start again: the
        account sees the run, and the chat of the run, when it has one, is not deleted. The
        caller checks that the account can use the workflows of ``runs``."""
        # The chat module imports the durable package. This import cannot be at the top.
        from druks.chat.models import Conversation  # noqa: PLC0415

        failed_run_ids = [run.id for run in runs if run.state == RunState.FAILED]
        if not account or not failed_run_ids:
            return set()
        catalog = await Catalog.current(session)
        statement = (
            select(cls.id)
            .outerjoin(Conversation, Conversation.id == cls.conversation_id)
            .where(
                cls.id.in_(failed_run_ids),
                cls.is_visible_to(account, catalog),
                Conversation.is_active,
                cls.has_its_files(catalog),
            )
        )
        return set(await session.scalars(statement))

    @classmethod
    def has_its_files(cls, catalog: Catalog) -> sqlalchemy.ColumnElement[bool]:
        """Whether Druks still has the files that the run started on. A run of a Python class
        needs none."""
        removed = select(Release.id).where(Release.state == ReleaseState.REMOVED)
        fingerprint = cls._get_fingerprint(cls.id)
        # A run from before Druks kept the files needs the file that it started on.
        is_same = [
            (cls.kind == kind) & (fingerprint.is_(None) | (fingerprint == workflow.digest))
            for kind, workflow in catalog.workflows.items()
            if workflow.is_manifest
        ]
        return sqlalchemy.or_(
            cls.release_id.not_in(removed),
            cls.release_id.is_(None) & sqlalchemy.or_(sqlalchemy.false(), *is_same),
            cls.kind.in_(catalog.python_kinds),
        )

    @staticmethod
    def _get_fingerprint(run_id: sqlalchemy.ColumnElement | str) -> sqlalchemy.ScalarSelect:
        """The fingerprint of its file that a run from before Druks kept the files started on."""
        return WorkflowStatus.select_for_run(
            run_id, WorkflowStatus.attributes["fingerprint"].as_string()
        )

    @classmethod
    async def adopt_release(cls, session: AsyncSession, run_id: str, kind: str) -> str | None:
        """Give the run ``run_id`` of a file, which started before Druks kept the files of each
        release, the current release, and return it. Raise ``DefinitionError`` when the file is
        not the one that the run started on. None while Druks refuses the folder that holds the
        file, because an admin corrects the folder."""
        catalog = await Catalog.current(session)
        workflow = catalog.workflows.get(kind)
        started_on = await session.scalar(select(cls._get_fingerprint(run_id)))
        # A tick has none.
        if workflow and started_on in (None, workflow.digest):
            await session.execute(
                update(cls).where(cls.id == run_id).values(release_id=catalog.release_id)
            )
            return catalog.release_id
        if workflow or not await Release.get_refused_folder(session):
            raise DefinitionError(FILE_CHANGED_FAILURE)
        return None

    async def load_workflow(self) -> "type[Workflow]":
        """The class of the workflow of this run. A run of a file has the version of its file
        that it started on. Raise ``DefinitionError`` when Druks cannot make it."""
        # The definitions make workflows.
        from druks.manifests.definitions import Definitions  # noqa: PLC0415

        workflow = registry.get_workflow(self.kind)
        if workflow and not workflow.is_of_file:
            return workflow
        release_id = self.release_id
        if not release_id:
            release_id = await Run.adopt_release(self.session, self.id, self.kind)
        if not release_id:
            raise DefinitionError(
                "Druks refused the folder that holds the file of this workflow. Correct the "
                "folder first."
            )
        return (await Definitions.of(self.session, release_id)).get_workflow(self.kind)

    @classmethod
    async def list_held_releases(cls, session: AsyncSession, catalog: Catalog) -> set[str]:
        """The release of each run of a file that still needs it: a live run, a run that a live
        run started, because a replay of that run names it, and a run that failed in the last
        30 days and that a person can still start again. Of the runs of a workflow on one
        subject, that is only the one that ``get_latest_for_subject`` gives."""
        run = cls.join_status()
        child, parent = aliased(workflow_status), aliased(workflow_status)
        has_live_parent = (
            select(child.c.workflow_uuid)
            .join(parent, parent.c.workflow_uuid == child.c.parent_workflow_id)
            .where(
                child.c.workflow_uuid == run.id,
                parent.c.status.in_(["ENQUEUED", "PENDING", "DELAYED", "SUSPENDED"]),
            )
            .exists()
        )
        place = func.row_number().over(
            partition_by=(run.kind, run.subject_app, run.subject_type, run.subject_id),
            order_by=run.order_by_latest(),
        )
        runs = (
            select(
                run.kind,
                run.release_id,
                run.state,
                run.updated_at,
                (run.subject_id.is_(None) | (place == 1)).label("is_latest"),
                has_live_parent.label("has_live_parent"),
            )
            .subquery()
            .c
        )
        can_start_again = sqlalchemy.and_(
            runs.state == RunState.FAILED,
            runs.updated_at >= Base.utc_now() - timedelta(days=RETRY_DAYS),
            runs.is_latest,
        )
        held = select(runs.release_id).where(
            runs.release_id.is_not(None),
            runs.kind.not_in(catalog.python_kinds),
            runs.state.in_(ACTIVE_STATES) | runs.has_live_parent | can_start_again,
        )
        return set(await session.scalars(held.distinct()))

    @classmethod
    def get_status_runs(
        cls,
        workflows: "Sequence[type[Workflow] | WorkflowRecord]",
        account: Account | None,
        catalog: Catalog,
        *,
        identities: Sequence[tuple[str, str, str]] | None = None,
    ) -> sqlalchemy.Subquery:
        """The status run of each subject: the run that gives it its status across workflows.
        A person who sees the row sees its status even when they cannot
        start the workflow.

        For each workflow, use its newest start or the run that DBOS dequeued
        if others wait in line. Across workflows, the oldest open question for
        the caller comes first, then other open questions, work in progress,
        a failure, a cancelled or orphaned run, and the last success. A person
        still has to look at a failure, so the cancellation of another workflow
        does not hide it. For successes, use the last finish.
        The newest start breaks ties, then the highest run id."""
        ranked_runs = cls.join_status()._get_ranked_runs(workflows, account, catalog)
        # ast-grep-ignore: rule-2 -- An empty list selects no subjects. None selects all.
        if identities is not None:
            columns = ranked_runs.selected_columns
            subject = tuple_(columns.subject_app, columns.subject_type, columns.subject_id)
            ranked_runs = ranked_runs.where(subject.in_(identities))
        runs = ranked_runs.subquery()
        run = runs.c
        identity = (run.subject_app, run.subject_type, run.subject_id)
        priority = sqlalchemy.case(
            (run.needs_answer, 0),
            (run.state == RunState.PARKED, 1),
            (run.state.in_(ACTIVE_STATES), 2),
            (run.state == RunState.FAILED, 3),
            (run.state.in_(STOPPED_STATES), 4),
            else_=5,
        )
        asked_at = sqlalchemy.case((run.needs_answer, run.input_requested_at))
        finished_at = sqlalchemy.case((run.state == RunState.FINISHED, run.updated_at))
        return (
            select(runs)
            .where(run.rank == 1)
            .distinct(*identity)
            .order_by(
                *identity,
                priority,
                asked_at,
                finished_at.desc(),
                run.created_at.desc(),
                run.run_id.desc(),
            )
            .subquery()
        )

    @classmethod
    async def list_latest_for_workflows(
        cls, session: AsyncSession, names: Sequence[str], account: Account | None, limit: int
    ) -> dict[str, list["Run"]]:
        """The ``limit`` newest runs of each workflow of ``names`` that ``account`` may
        see, newest first, keyed by kind, in one statement. A workflow with no record has
        no subject, so its newest run speaks for it. A file that Druks refuses has runs
        and no workflow in the catalog, so this read takes names."""
        is_visible = cls.is_visible_to(account, await Catalog.current(session))
        ranked_runs = (
            select(
                cls.id.label("run_id"),
                func.row_number()
                .over(partition_by=cls.kind, order_by=(cls.created_at.desc(), cls.id.desc()))
                .label("rank"),
            )
            .where(cls.kind.in_(names), is_visible)
            .subquery()
        )
        statement = (
            select(cls)
            .join_from(cls, ranked_runs, ranked_runs.c.run_id == cls.id)
            .where(ranked_runs.c.rank <= limit)
            .order_by(ranked_runs.c.rank)
        )
        runs = {}
        for run in await session.scalars(statement):
            runs.setdefault(run.kind, []).append(run)
        return runs

    @classmethod
    async def list_recent(
        cls,
        session: AsyncSession,
        workflows: "Sequence[type[Workflow] | WorkflowRecord]",
        account: Account | None,
        limit: int,
    ) -> list["Run"]:
        """The ``limit`` newest runs of all ``workflows`` together that ``account`` may see,
        newest first, each with its subject and its agent calls."""
        is_visible = cls.is_visible_to(account, await Catalog.current(session))
        statement = (
            select(cls)
            .options(
                undefer(cls.subject_app),
                undefer(cls.subject_type),
                undefer(cls.subject_id),
                selectinload(cls.agent_calls),
            )
            .where(cls.is_run_of(workflows), is_visible)
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(limit)
        )
        return list(await session.scalars(statement))

    @classmethod
    async def list_latest_started_by(
        cls, session: AsyncSession, names: Sequence[str], account: Account
    ) -> dict[str, "Run"]:
        """The newest run of each workflow of ``names`` that ``account`` started by
        itself, keyed by kind. A schedule, an event with no ``actor`` and another workflow
        start a run for an account too. Run now does not record who pressed it."""
        is_visible = cls.is_visible_to(account, await Catalog.current(session))
        runs = await session.scalars(
            select(cls)
            .join(workflow_status, workflow_status.c.workflow_uuid == cls.id)
            .where(
                cls.kind.in_(names),
                cls.account_id == account.id,
                is_visible,
                cls.started_by.is_(None),
                workflow_status.c.schedule_name.is_(None),
            )
            .distinct(cls.kind)
            .order_by(cls.kind, cls.created_at.desc(), cls.id.desc())
        )
        return {run.kind: run for run in runs}

    @classmethod
    async def get_waiting_id(
        cls, session: AsyncSession, queue_partition_key: str, account: Account | None
    ) -> str | None:
        """The newest run that waits in the line ``queue_partition_key`` and has recorded no
        step, so it has not read its record yet. A run that recovery or a retry put back
        in the line has recorded steps. With ``account``, only a run of that account."""
        statement = (
            select(workflow_status.c.workflow_uuid)
            .where(
                workflow_status.c.queue_partition_key == queue_partition_key,
                workflow_status.c.status == "ENQUEUED",
                ~select(operation_outputs.c.workflow_uuid)
                .where(operation_outputs.c.workflow_uuid == workflow_status.c.workflow_uuid)
                .exists(),
            )
            # created_at holds milliseconds. The uuid7 id settles two starts in one.
            .order_by(workflow_status.c.created_at.desc(), workflow_status.c.workflow_uuid.desc())
            .limit(1)
        )
        if account:
            statement = statement.join(cls, cls.id == workflow_status.c.workflow_uuid).where(
                cls.account_id == account.id
            )
        return await session.scalar(statement)

    @classmethod
    async def list_models_without_credit(cls, session: AsyncSession) -> list[str]:
        """The models whose calls the runs hold back until an API key has credit."""
        model = event_expression(cls.id, "phase_model")
        return list(
            await session.scalars(
                select(model)
                .select_from(cls)
                .where(cls.state == RunState.RUNNING.value, cls.phase == CREDIT_WAIT_PHASE)
                .distinct()
            )
        )

    @classmethod
    async def list_step_changed(cls, session: AsyncSession) -> list["Run"]:
        """The runs that failed in the last day, with no failure recorded, on a step that
        the code of their workflow no longer has at that place, or on a version of their file
        that Druks cannot run. A run that someone already retried is left out: its retry goes
        on."""
        a_day_ago = int((Base.utc_now() - timedelta(days=1)).timestamp() * 1000)
        retry = workflow_status.alias("retry")
        runs = list(
            await session.scalars(
                select(cls)
                .join(workflow_status, workflow_status.c.workflow_uuid == cls.id)
                .where(
                    workflow_status.c.status == "ERROR",
                    workflow_status.c.updated_at >= a_day_ago,
                    cls.failure.is_(None),
                    ~select(retry.c.workflow_uuid).where(retry.c.forked_from == cls.id).exists(),
                )
            )
        )
        step_changed_runs = []
        # DBOS reads an empty list of ids as no filter, and lists every workflow.
        if runs:
            workflows = await engine.list_workflows([run.id for run in runs], load_output=True)
            errors = {workflow.workflow_id: workflow.error for workflow in workflows}
            for run in runs:
                match errors[run.id]:
                    case (
                        dbos_error.DBOSUnexpectedStepError(inputs=(run.id, *_)) | DefinitionError()
                    ):
                        step_changed_runs.append(run)
        return step_changed_runs

    @classmethod
    def open_subject_ids(
        cls,
        subject_app: str,
        subject_type: str,
        catalog: Catalog,
        *,
        workflows: "Sequence[type[Workflow] | WorkflowRecord]",
    ) -> Select:
        """The subjects of ``subject_type``, which ``subject_app`` defines, whose status run
        among ``workflows`` has not handed off, that run's most recent first — a subquery
        their own read composes.
        ``get_status_runs`` picks the run, so a subject is open when its status is.
        Cancelled work is not open: the person who cancelled it does not want it back in
        the list."""
        status_runs = cls.get_status_runs(workflows, None, catalog)
        return (
            select(status_runs.c.subject_id)
            .where(
                status_runs.c.subject_app == subject_app,
                status_runs.c.subject_type == subject_type,
                status_runs.c.state.in_([run_state.value for run_state in OPEN_STATES]),
            )
            .order_by(status_runs.c.created_at.desc())
        )

    @classmethod
    def _get_ranked_runs(
        cls,
        workflows: "Sequence[type[Workflow] | WorkflowRecord] | None",
        account: Account | None,
        catalog: Catalog,
        *,
        include_subjectless: bool = False,
    ) -> Select:
        """The runs of each workflow, their rank on each subject and whether
        they need an answer from the caller.

        The run that DBOS took from the queue ranks first while it works or
        waits for an answer. Otherwise the newest start ranks first. The
        highest run id breaks ties. Each run without a subject ranks on its own."""
        needs_answer = sqlalchemy.false()
        if account:
            needs_answer = cls.needs_answer_from(account, catalog)
        ranked_runs = select(
            cls.subject_app,
            cls.subject_type,
            cls.subject_id,
            cls.subject_key,
            needs_answer.label("needs_answer"),
            cls.id.label("run_id"),
            cls.kind,
            cls.account_id,
            cls.failure,
            cls.created_at,
            cls.updated_at,
            cls.input_requested_at,
            func.left(cls.input_request["label"].as_string(), 240).label("request_label"),
            cls.input_request["presentation"].as_string().label("presentation"),
            cls.input_request["url"].as_string().label("request_url"),
            cls.input_request["approver"].as_string().label("approver"),
            cls.state,
            func.row_number()
            .over(
                partition_by=(
                    cls.kind,
                    cls.subject_app,
                    cls.subject_type,
                    func.coalesce(cls.subject_id, cls.id),
                ),
                order_by=cls.order_by_latest(),
            )
            .label("rank"),
        )
        # ast-grep-ignore: rule-2 -- An empty list permits no workflow. None permits all.
        if workflows is not None:
            ranked_runs = ranked_runs.where(cls.is_run_of(workflows))
        if not include_subjectless:
            ranked_runs = ranked_runs.where(cls.subject_id.is_not(None))
        return ranked_runs

    @classmethod
    def get_open_subjects(
        cls,
        catalog: Catalog,
        *,
        workflows: "Sequence[type[Workflow] | WorkflowRecord] | None" = None,
        states: Sequence[RunState] = OPEN_STATES,
        include_subjectless: bool = False,
        account: Account | None,
    ) -> Select:
        """Current runs per kind and subject that ``account`` sees, as
        ``is_visible_to`` says. The query ranks them before it filters by state. It leaves
        out a failure on a deleted row, because nobody can start that work again."""
        runs = cls.join_status()
        ranked_runs = runs._get_ranked_runs(
            workflows, account, catalog, include_subjectless=include_subjectless
        )
        visible_runs = ranked_runs.where(runs.is_visible_to(account, catalog)).subquery()
        latest_call_id = (
            select(AgentCall.id)
            .where(AgentCall.run_id == visible_runs.c.run_id)
            .order_by(AgentCall.created_at.desc(), AgentCall.id.desc())
            .limit(1)
            .scalar_subquery()
            .label("latest_call_id")
        )
        return (
            select(visible_runs, latest_call_id)
            .where(
                visible_runs.c.rank == 1,
                visible_runs.c.state.in_([run_state.value for run_state in states]),
                ~sqlalchemy.and_(
                    visible_runs.c.state.in_((RunState.FAILED, RunState.ORPHANED)),
                    cls._is_on_deleted_row(visible_runs, catalog),
                ),
            )
            .order_by(visible_runs.c.created_at.desc(), visible_runs.c.run_id.desc())
        )

    @staticmethod
    def _is_on_deleted_row(
        runs: sqlalchemy.Subquery, catalog: Catalog
    ) -> sqlalchemy.ColumnElement[bool]:
        """Whether the row that a run of ``runs`` works on is deleted. A subject that is no
        row, such as a pull request, is never deleted."""
        run = runs.c
        is_deleted = [
            sqlalchemy.and_(
                run.kind == workflow.kind,
                run.subject_type == subject.subject_type,
                run.subject_id.not_in(select(subject.get_id(subject.get_table()))),
            )
            for workflow in catalog.workflows.values()
            if (subject := catalog.subject_of(workflow)) and subject.table
        ]
        # A run with no subject gives NULL, which is not true.
        return sqlalchemy.or_(sqlalchemy.false(), *is_deleted).is_(sqlalchemy.true())

    @classmethod
    def get_inbox_runs(
        cls,
        account: Account,
        workflows: "Sequence[type[Workflow] | WorkflowRecord]",
        catalog: Catalog,
    ) -> sqlalchemy.Subquery:
        """The runs of ``workflows`` that the Inbox of ``account`` counts and lists:
        each question for them, and the work and the failures that ``is_owned_by``
        gives them."""
        runs = cls.get_open_subjects(
            catalog,
            workflows=workflows,
            states=(RunState.PARKED, RunState.RUNNING, RunState.FAILED, RunState.ORPHANED),
            include_subjectless=True,
            account=account,
        ).order_by(None)
        run = runs.selected_columns
        owned_run_ids = select(cls.id).where(cls.is_owned_by(account))
        return runs.where(
            sqlalchemy.case(
                (run.state == RunState.PARKED, run.needs_answer),
                else_=run.run_id.in_(owned_run_ids),
            )
        ).subquery()

    @classmethod
    def has_newer_start(cls) -> sqlalchemy.ColumnElement:
        """Whether a later run of the same work replaces the run. The work is the workflow
        for one account and for one item of a schedule. A task in words that no schedule
        starts is the work of its chat, because each such task is a run of one workflow."""
        # The chat workflows import the durable package. This import cannot be at the top.
        from druks.chat.workflows import RunTask  # noqa: PLC0415

        newer = aliased(cls)
        return (
            select(newer.id)
            .where(
                newer.kind == cls.kind,
                newer.account_id == cls.account_id,
                newer.schedule_id.is_not_distinct_from(cls.schedule_id),
                newer.schedule_item.is_not_distinct_from(cls.schedule_item),
                sqlalchemy.or_(
                    cls.kind != RunTask.kind,
                    cls.schedule_id.is_not(None),
                    newer.conversation_id == cls.conversation_id,
                ),
                tuple_(newer.created_at, newer.id) > tuple_(cls.created_at, cls.id),
            )
            .correlate(cls)
            .exists()
        )

    @classmethod
    async def get_duration(cls, run_id: str, kind: str) -> timedelta:
        """How long the workflow's own steps and agent calls have taken, as DBOS timed
        them. A wait for an answer, a sleep and a restart count nothing. A step still
        running counts nothing yet. A fork keeps the steps it reused, with their times."""
        steps = await engine.list_workflow_steps(run_id)
        return timedelta(
            milliseconds=sum(
                step["completed_at_epoch_ms"] - step["started_at_epoch_ms"]
                for step in steps
                # The workflow's own steps, as ``retry`` picks them.
                if step["function_name"].startswith(f"{kind}.")
            )
        )

    def get_link(self) -> str | None:
        """The run's page in the dashboard. An installation with no endpoint has none."""
        endpoint = get_settings().urls.endpoint.rstrip("/")
        return f"{endpoint}/runs/{self.id}" if endpoint else None

    async def get_for_display(self) -> str | None:
        """What the run is about, on one line for a person: its subject, or the item and the
        start of its task. A run about neither has none."""
        # Chat imports the durable package.
        from druks.chat.workflows import RunTask  # noqa: PLC0415

        if self.subject_key:
            return self.subject_key
        task = RunTask.list_tasks([self]).get(self.id)
        if not task:
            return
        words = " ".join(task["task"].split())
        if len(words) > TASK_LENGTH:
            words = words[: TASK_LENGTH - 1] + "…"
        if task["item"]:
            return f"{task['item']} · {words}"
        return words

    @staticmethod
    async def get_first_id(session: AsyncSession, run_id: str) -> str:
        """The id of the first run of the retry chain of the run ``run_id``: that run, or
        the first run that it retries."""
        return await session.scalar(
            select(workflow_status.c.workflow_uuid).where(
                workflow_status.c.workflow_uuid.in_(retry_chain(run_id)),
                workflow_status.c.forked_from.is_(None),
            )
        )

    @classmethod
    async def has_active_retry(cls, session: AsyncSession, run_id: str) -> bool:
        """Whether a retry of the run ``run_id`` has not ended."""
        retried = workflow_status.alias()
        retry_id = await session.scalar(
            select(cls.id)
            .join(retried, retried.c.workflow_uuid == cls.id)
            .where(retried.c.forked_from == run_id, cls.state.in_(ACTIVE_STATES))
            .limit(1)
        )
        return bool(retry_id)

    async def get_first_started_at(self) -> datetime:
        """When the first run of the retry chain started: this run, or the first run that
        it retries."""
        if self.retry_from:
            # A retry starts after the run that it retries. The first run is the oldest.
            return await self.session.scalar(
                select(func.min(Run.created_at)).where(Run.id.in_(retry_chain(self.id)))
            )
        return self.created_at

    async def get_ask(self) -> dict:
        # The parked ask with its label and its artifact. An in-app review's ask names
        # neither. A parked run cannot produce new artifacts. The latest resolves here
        # on demand. Fields the gate declared win.
        ask = self.input_request
        if not ask:
            raise ValueError(f"run {self.id} is not parked on an ask")
        if ask.get("presentation") != "in_app":
            return ask
        if "controls" in ask:
            # A question that parked before a control kept its label shows the same words.
            controls = [
                {"label": self.get_control_label(ask, control["id"]), **control}
                for control in ask["controls"]
            ]
            ask = ask | {"controls": controls}
        artifact = await Artifact.get_latest_for_run(self.session, self.id)
        return {
            "label": f"Review: {artifact.title}" if artifact else "Review",
            "artifact_id": artifact.id if artifact else None,
            **ask,
        }

    @staticmethod
    def get_control_label(ask: dict, control: str) -> str:
        """The words on the button of ``control`` in the question ``ask``. The question
        of an approval reads Approve and Reject. A question that lets a workflow use
        something of the person reads Allow."""
        if ask.get("allows") and control == "continue":
            return "Allow"
        if ask.get("approves"):
            if control == "continue":
                return "Approve"
            if control == "stop":
                return "Reject"
        return control.replace("_", " ").capitalize()

    @staticmethod
    def _list_owned_kinds(catalog: Catalog) -> list[str]:
        """The workflows whose runs work on a subject that belongs to one account. Only the
        owner starts a run on such a row, so the account of the run is the owner, also
        once the row is deleted."""
        return [
            workflow.kind
            for workflow in catalog.workflows.values()
            if (subject := catalog.subject_of(workflow)) and subject.has_owner
        ]

    async def is_hidden_from(self, account: Account | None) -> bool:
        """Whether ``is_visible_to`` hides the run from ``account``. A read of a hidden run
        answers as for a run that does not exist."""
        is_visible = Run.is_visible_to(account, await Catalog.current(self.session))
        return not await self.session.scalar(select(is_visible).where(Run.id == self.id))

    @classmethod
    def is_visible_to(cls, account: Account | None, catalog: Catalog) -> sqlalchemy.ColumnElement:
        """The runs that ``account`` can see, which is None for a person with no account.
        Only its own account sees a run that works on a row of one account, a run that
        writes the text of an agent for the editor, a review of a conversation for a lesson
        of its agent, or a task of a private agent or of a draft. Another workflow that a
        private agent starts can concern more people, such as an approver, so the agent
        hides none of its runs."""
        # Agents, chat, schedules and services import the durable package.
        from druks.agents.enums import AgentKind  # noqa: PLC0415
        from druks.agents.models import Agent  # noqa: PLC0415
        from druks.chat.models import Conversation  # noqa: PLC0415
        from druks.chat.workflows import (  # noqa: PLC0415
            DraftAgent,
            ImproveInstructions,
            ProposeLesson,
            RunTask,
        )
        from druks.schedules.models import Schedule  # noqa: PLC0415
        from druks.services import Connection  # noqa: PLC0415

        personal_kinds = [
            *cls._list_owned_kinds(catalog),
            DraftAgent.kind,
            ImproveInstructions.kind,
            ProposeLesson.kind,
        ]
        # A watcher can poll a card and the sign-in of a person under the same kind. Only
        # that person sees the poll of the sign-in.
        watcher_kinds = [watcher.kind for watcher in catalog.watchers.values()]

        is_private = sqlalchemy.or_(Agent.is_private, Agent.kind == AgentKind.DRAFT)
        # A task that a schedule for a room started has no conversation until it reports.
        is_from_private_agent = sqlalchemy.or_(
            select(Conversation.id)
            .join(Agent, Agent.id == Conversation.agent_id)
            .where(Conversation.id == cls.conversation_id, is_private)
            .correlate(cls)
            .exists(),
            select(Schedule.id)
            .join(Agent, Agent.id == Schedule.agent_id)
            .where(Schedule.id == cls.schedule_id, is_private)
            .correlate(cls)
            .exists(),
        )
        return sqlalchemy.or_(
            cls.account_id == (account.id if account else None),
            sqlalchemy.and_(
                cls.kind.not_in(personal_kinds),
                sqlalchemy.or_(
                    cls.kind.not_in(watcher_kinds),
                    cls.subject_type.is_distinct_from(Connection.subject_type),
                ),
                sqlalchemy.or_(cls.kind != RunTask.kind, sqlalchemy.not_(is_from_private_agent)),
            ),
        )

    def is_answerable_by(self, account: Account) -> bool:
        """Whether the account can answer the ask that the run waits on. When the ask
        names an approver, only that account can."""
        return self.input_request.get("approver") in (None, account.username)

    async def close_park_notifications(self) -> None:
        """Queue the close of the messages that ask the question this run is parked on, in
        the session's transaction. The fixed id makes a repeat a no-op. A step that runs
        again queues nothing new."""
        parked_at = self.input_requested_at.isoformat()
        options: EnqueueOptions = {
            "workflow_name": CLOSE_WORKFLOW,
            "queue_name": NOTIFICATIONS_QUEUE,
            "workflow_id": f"{CLOSE_WORKFLOW}:{self.id}:{parked_at}",
        }
        await enqueue_in_transaction(self.session, options, self.id, parked_at)

    async def resume(self, **fields) -> bool:
        """Answer the gate that this run is parked on, and say whether the round took
        the answer. A round takes one answer. A second resumer of the round gets False
        and sends nothing."""
        # Send the reply to its recv topic so that the workflow's Gate.wait() wakes and
        # validates it. The run binds (id, gate). A resumer needs neither. It also cannot
        # target a gate that the run is not on. A None topic silently sends the reply
        # into the void.
        if not self.input_gate:
            raise ValueError(f"run {self.id} is not parked on a gate")
        # DBOS drops a second reply and does not say so. The claim tells the resumer.
        if not await get_client().set(self.answer_claim, "1", nx=True, ex=ANSWER_CLAIM_SECONDS):
            return False
        # The idempotency key names the parked round the resumer read (each park
        # stamps a fresh input_requested_at beside the gate). One round admits one
        # reply. DBOS keeps a consumed notification under its key. A duplicate —
        # concurrent or late — collapses against it instead of buffering FIFO on
        # the topic and ghost-resuming the gate's next round with a stale answer.
        await engine.send(
            self.id,
            fields,
            topic=self.input_gate,
            idempotency_key=f"{self.input_gate}:{self.input_requested_at}",
        )
        return True

    async def get_subject(self) -> dict[str, str | None] | None:
        # Workflow.start() stamps it. A run with no subject has none, and its attributes
        # can still hold its depth.
        attributes = await self.session.scalar(
            select(workflow_status.c.attributes).where(workflow_status.c.workflow_uuid == self.id)
        )
        if attributes and "subject_type" in attributes:
            return {
                "app": attributes["subject_app"],
                "type": attributes["subject_type"],
                "id": attributes["subject_id"],
            }
        return

    async def get_step_change(self) -> dbos_error.DBOSUnexpectedStepError | None:
        """The error that ended this run's replay on a step that the code of its workflow
        no longer has at that place. A parent that waited for such a run carries the
        error of the other run: it is not its own."""
        match await self.get_error():
            case dbos_error.DBOSUnexpectedStepError(inputs=(self.id, *_)) as error:
                return error
        return

    async def get_error(self) -> Exception | None:
        """The error that DBOS has for this run."""
        return (await engine.get_workflow_status(self.id)).error

    async def record_step_change(self) -> None:
        """Queue the record of this run's failure, which the run itself could not record,
        once."""
        options: EnqueueOptions = {
            "workflow_name": STEP_CHANGED_WORKFLOW,
            "queue_name": TASK_QUEUE,
            "workflow_id": f"{STEP_CHANGED_WORKFLOW}:{self.id}",
        }
        await enqueue_in_transaction(self.session, options, self.id)

    async def cancel(
        self,
        *,
        failure: str | None = None,
        from_conversation_id: str | None = None,
        is_operator_stop: bool = False,
    ) -> None:
        """Cancel the run with ``failure`` as its reason. Also record an operator stop
        on the run's subject. Then cancel, in the same way, each run that this run started
        and waits for, when it has not ended, and the runs that those runs started so. A
        run that DBOS cancelled already gets the rest."""
        # The flush below expires this computed column.
        key = self.subject_key if is_operator_stop else None
        # A parked run's question ends with it. The question's messages close.
        if self.input_gate:
            await self.close_park_notifications()
        gate = self.input_gate
        requested_at = self.input_requested_at
        # Clear the ask (so that nothing tries to answer it) and keep the operator's
        # reason. Then cancel the DBOS workflow. That writes the CANCELLED status that
        # state derives from, dequeues it, and frees the subject's dedup slot. A new
        # run can start now rather than at GATE_TTL. The session never wrote state. A
        # Run that a session read before this call still carries the old one. Expire
        # or re-select it before serializing it.
        self.input_gate = None
        self.input_request = None
        self.failure = failure
        await self.session.flush()
        await engine.cancel_workflow(self.id)
        if gate:
            record_gate_wait(self.id, gate=gate, parked_at=requested_at, is_answered=False)
        # A cancelled run runs no more steps. A workflow of its own reports it. A
        # cancel from the run's own chat gets no report. That turn tells the person.
        if self.conversation_id and self.conversation_id != from_conversation_id:
            options: EnqueueOptions = {
                "workflow_name": POST_CANCEL_WORKFLOW,
                "queue_name": TASK_QUEUE,
                "workflow_id": f"{POST_CANCEL_WORKFLOW}:{self.id}",
            }
            await enqueue_in_transaction(self.session, options, self.id)
        # The run's status shows the cancel wherever the cancel came from.
        options: EnqueueOptions = {
            "workflow_name": REFRESH_STATUS_WORKFLOW,
            "queue_name": NOTIFICATIONS_QUEUE,
            "workflow_id": f"{REFRESH_STATUS_WORKFLOW}:{self.id}",
        }
        await enqueue_in_transaction(self.session, options, self.id)
        # The body raises DBOSWorkflowCancelledError and re-raises without
        # emitting. The canceller announces the terminal state itself.
        subject = await self.get_subject()
        if subject:
            await publish(
                self.session,
                WorkflowEvent.CANCELLED,
                subject=subject,
                kind=self.kind,
                failure=failure,
            )
            if is_operator_stop:
                workflow = await Catalog.for_run(self.session, self)
                await Event.emit(
                    self.session,
                    type=WorkflowEvent.CANCELLED,
                    subject=subject,
                    key=key,
                    run=self.id,
                    kind=self.kind,
                    facts={"failure": failure},
                    app=workflow.app if workflow else None,
                )
        steps = await engine.list_workflow_steps(self.id)
        # A wait names its run too. Only a start says that this run started it.
        started_ids = [
            step["child_workflow_id"]
            for step in steps
            if step["child_workflow_id"] and step["function_name"] != "DBOS.getResult"
        ]
        called_runs = list(
            await self.session.scalars(
                select(Run)
                .where(
                    Run.id.in_(started_ids),
                    Run.state.in_(ACTIVE_STATES),
                    # Another start can join the run of a subject, so only a run with no
                    # subject stops.
                    Run.subject_type.is_(None),
                )
                .execution_options(populate_existing=True)
            )
        )
        for called_run in called_runs:
            if called_run.is_called:
                await called_run.cancel(
                    failure=failure,
                    from_conversation_id=from_conversation_id,
                    is_operator_stop=is_operator_stop,
                )

    async def retry(self) -> str:
        steps = await engine.list_workflow_steps(self.id)
        failed_ids = set(
            await self.session.scalars(
                select(operation_outputs.c.function_id).where(
                    operation_outputs.c.workflow_uuid == self.id,
                    operation_outputs.c.error.is_not(None),
                )
            )
        )
        # A failed attempt does not choose the start when a later attempt of the same step
        # finished. The body can refuse a step's result. Then no step failed. The fork
        # goes to the workflow's last own step. A lifecycle step replays the old run's record.
        finished_ids = {
            step["function_name"]: step["function_id"]
            for step in steps
            if step["function_id"] not in failed_ids
        }
        failed_steps = [
            step
            for step in steps
            if step["function_id"] in failed_ids
            and finished_ids.get(step["function_name"], 0) < step["function_id"]
        ]
        own_steps = [step for step in steps if step["function_name"].startswith(f"{self.kind}.")]
        start_step = max((step["function_id"] for step in failed_steps or own_steps), default=1)
        last_own_id = max((step["function_id"] for step in own_steps), default=0)
        # The waits for the runs that this run started after its last own step.
        waits = [
            step
            for step in steps
            if step["function_id"] > last_own_id and step["function_name"] == "DBOS.getResult"
        ]
        replaced_runs = {}
        # A replay that met a changed step goes on from that step, on the new code. The
        # steps before it keep their results. Only the worker reads which step that is.
        step_change = None
        if self.failure_kind == FailureKind.STEP_CHANGED:
            step_change = await self.get_step_change()
        if step_change:
            start_step = step_change.inputs[1]
        elif waits:
            # The run stopped while it waited for runs that it started. The fork goes to
            # the first wait and keeps each start, so a run that finished keeps its
            # result. DBOS gives a kept start the id of another run only at the fork, so
            # each run that did not finish starts again before it.
            start_step = waits[0]["function_id"]
            for wait in waits:
                if wait["function_id"] in failed_ids:
                    run = await self.session.get_one(Run, wait["child_workflow_id"])
                    replaced_runs[str(uuid7())] = run
        return await self._go_on(steps, start_step, self.release_id, replaced_runs)

    async def has_changed_file(self) -> bool:
        """Whether this run stopped and the current release has another version of its file, on
        which a person can continue it. The Step files that the workflow uses are a part of the
        version. The files of the two releases say it. A catalog does not, because Druks can
        have none of an earlier release."""
        if self.state not in (RunState.FAILED, RunState.PARKED):
            return False
        catalog = await Catalog.current(self.session)
        current = catalog.workflows.get(self.kind)
        if not current or not current.manifest:
            return False
        has_its_files = Run.has_its_files(catalog)
        if not await self.session.scalar(select(has_its_files).where(Run.id == self.id)):
            return True
        if self.release_id in (None, catalog.release_id):
            return False
        names = [("App", current.app) if current.app else ("Workflow", self.kind)]
        names += [("Step", step.uses) for step in current.manifest.steps if step.uses]
        started_on, newest = [
            await ReleaseFile.list_digests(self.session, release_id, names)
            for release_id in (self.release_id, catalog.release_id)
        ]
        return started_on != newest

    async def continue_on_current_file(self) -> str:
        """Start a run that goes on with the work of this one on the current file of its
        workflow, and return its id. It keeps the steps that this run finished, and does the
        step where this run stopped from its start. A run that waits for a person ends, because
        the new run asks again. Raise ``ContinueRefusedError`` when the file does not have
        the finished steps any more."""
        # The continuation reads the definitions, which make workflows.
        from druks.manifests.continuation import Continuation  # noqa: PLC0415

        workflow = registry.get_workflow(self.kind)
        if not workflow or not workflow.manifest:
            raise ContinueRefusedError("the current release has no file of its workflow")
        start_step = (await Continuation.of(self.session, self, workflow)).find_start()
        steps = await engine.list_workflow_steps(self.id)
        release_id = (await Catalog.current(self.session)).release_id
        run_id = await self._go_on(steps, start_step, release_id)
        if self.is_parked:
            # The chat of the run hears from the run that goes on.
            await self.cancel(failure=CONTINUED_FAILURE, from_conversation_id=self.conversation_id)
        return run_id

    @classmethod
    async def count_on_earlier_files(
        cls, session: AsyncSession, before: Catalog, after: Catalog
    ) -> int:
        """How many live runs go on with the version of a file that they started on, of the
        workflows that the release ``after`` changed or dropped since ``before``."""
        changed = [
            kind
            for kind, workflow in before.workflows.items()
            if workflow.manifest
            and (kind not in after.workflows or after.workflows[kind].digest != workflow.digest)
        ]
        run = cls.join_status()
        return await session.scalar(
            select(func.count())
            .select_from(run)
            .where(run.kind.in_(changed), run.state.in_(ACTIVE_STATES))
        )

    async def _check_overlap(self, runs: "list[Run]") -> None:
        # A person starts ``runs`` again, and no question of another run ends for that. So a
        # parked run counts here too.
        workflows = (await Catalog.current(self.session)).workflows
        kinds = [
            run.kind
            for run in runs
            if (workflow := workflows.get(run.kind))
            and workflow.manifest
            and workflow.manifest.runs.must_not_overlap(is_by_schedule=False)
        ]
        for run in await Run.list_active(self.session, kinds):
            # A run that waits can go on itself, on the current file.
            if run.id != self.id:
                raise RunOverlapError(run.id, run.get_link())

    async def _go_on(
        self,
        steps: list[dict],
        start_step: int,
        release_id: str | None,
        replaced_runs: "dict[str, Run] | None" = None,
    ) -> str:
        """Start a run that takes the place of this one: it keeps the results of those of
        ``steps``, the steps of this run, that are before ``start_step``, and does the rest in
        ``release_id``. ``replaced_runs`` are runs that this one waited for, by the id of the run
        that starts again in place of each. Return the id of the new run. Raise
        ``RunOverlapError`` when one of them must not overlap an active run of its workflow."""
        replaced_runs = replaced_runs or {}
        await self._check_overlap([self, *replaced_runs.values()])
        workflow_id = str(uuid7())
        facts = {
            # The fork reuses the steps that parked, and the step that made the conversation.
            "input_requested_at": self.input_requested_at,
        }
        # A run can fail after the step that records its result, such as in its report to the
        # chat. The fork then reuses that step too.
        if any(
            step["function_name"] == "run.finished" and step["function_id"] < start_step
            for step in steps
        ):
            await self.session.refresh(self, ["result"])
            facts["result"] = self.result
        # Each row comes before its fork, because a fork can begin at once, and its row names
        # the release that it runs in. When Druks stops in between, the run is orphaned.
        async with get_session(_step_engine()) as session:
            for run_id, run in {workflow_id: self, **replaced_runs}.items():
                await Run.create_row(
                    session,
                    workflow_id=run_id,
                    kind=run.kind,
                    account_id=run.account_id,
                    input=run.input,
                    conversation_id=run.conversation_id,
                    schedule_id=run.schedule_id,
                    schedule_item=run.schedule_item,
                    release_id=release_id if run is self else run.release_id,
                )
            await session.execute(update(Run).where(Run.id == workflow_id).values(facts))
            await StepResult.copy(session, self.id, workflow_id, start_step=start_step)
            await session.commit()
        try:
            for run_id, run in replaced_runs.items():
                await engine.fork_workflow(run.id, 1, fork_id=run_id, queue_name=RUN_QUEUE)
            # A run in a line goes on in its line, so that a start during it waits.
            partition_key = await self.session.scalar(
                select(workflow_status.c.queue_partition_key).where(
                    workflow_status.c.workflow_uuid == self.id
                )
            )
            await engine.fork_workflow(
                self.id,
                start_step,
                fork_id=workflow_id,
                queue_name=SUBJECT_RUN_QUEUE if partition_key else RUN_QUEUE,
                queue_partition_key=partition_key,
                replacement_children={run.id: run_id for run_id, run in replaced_runs.items()},
            )
        except Exception:
            async with get_session(_step_engine()) as session:
                started = select(workflow_status.c.workflow_uuid)
                await session.execute(
                    sqlalchemy.delete(Run).where(
                        Run.id.in_([workflow_id, *replaced_runs]), Run.id.not_in(started)
                    )
                )
                await session.commit()
            raise
        async with get_session(_step_engine()) as session:
            # The fork reuses the steps that reported. It takes their status message.
            options: EnqueueOptions = {
                "workflow_name": REFRESH_STATUS_WORKFLOW,
                "queue_name": NOTIFICATIONS_QUEUE,
                "workflow_id": f"{REFRESH_STATUS_WORKFLOW}:{self.id}:{workflow_id}",
            }
            await enqueue_in_transaction(session, options, workflow_id)
            await session.commit()
        subject = await self.get_subject()
        if subject:
            if caller := await Account.get_current(self.session):
                workflow = await Catalog.for_run(self.session, self)
                await Event.emit(
                    self.session,
                    type=WorkflowEvent.RETRIED,
                    subject=subject,
                    key=self.subject_key,
                    run=workflow_id,
                    kind=self.kind,
                    facts={"person": caller.username},
                    app=workflow.app if workflow else None,
                )
            await publish(
                self.session,
                WorkflowEvent.RETRIED,
                subject=subject,
                kind=self.kind,
                run=workflow_id,
            )
        return workflow_id


class StepResult(Base):
    """What a step of a workflow of a manifest file returned. The pages of the workflow read
    it here, because DBOS keeps a Python object that only the worker can load."""

    __tablename__ = "durable_step_results"

    run_id: Mapped[str] = mapped_column(primary_key=True)
    # The number that DBOS gives the step in its run.
    function_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    # JSON and not JSONB, as on ``Run``.
    result: Mapped[JsonValue | None] = mapped_column(JSON(none_as_null=True), default=None)

    @classmethod
    async def record(
        cls, session: AsyncSession, *, run_id: str, function_id: int, result: object
    ) -> None:
        statement = pg_insert(cls).values(
            run_id=run_id,
            function_id=function_id,
            result=to_jsonable_python(result, inf_nan_mode="null"),
        )
        # DBOS can run a step again when it stopped before its checkpoint.
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[cls.run_id, cls.function_id],
                set_={"result": statement.excluded.result},
            )
        )

    @classmethod
    async def copy(
        cls, session: AsyncSession, run_id: str, fork_id: str, *, start_step: int
    ) -> None:
        """Give the run ``fork_id`` the results of the steps of the run ``run_id`` before
        ``start_step``. DBOS copies the checkpoints of the same steps to a fork."""
        await session.execute(
            pg_insert(cls).from_select(
                ["run_id", "function_id", "result"],
                select(sqlalchemy.literal(fork_id), cls.function_id, cls.result).where(
                    cls.run_id == run_id, cls.function_id < start_step
                ),
            )
        )

    @classmethod
    async def list_checkpoints(cls, session: AsyncSession, run_id: str) -> Sequence[RowMapping]:
        """The checkpoints of a run of a workflow of a manifest file, in the order of the
        run. ``output`` is what the step returned, and ``is_empty`` says that it ended and
        returned nothing. An agent call is a checkpoint too, and it has neither. ``is_failed``
        says that the checkpoint holds an error."""
        checkpoints = operation_outputs.c
        rows = await session.execute(
            select(
                checkpoints.function_name,
                checkpoints.child_workflow_id,
                checkpoints.started_at_epoch_ms,
                cls.result.label("output"),
                (cls.run_id.is_not(None) & cls.result.is_(None)).label("is_empty"),
                checkpoints.function_id,
                checkpoints.error.is_not(None).label("is_failed"),
            )
            .outerjoin_from(
                operation_outputs,
                cls,
                (cls.run_id == checkpoints.workflow_uuid)
                & (cls.function_id == checkpoints.function_id)
                # A step can write its result, stop, and then fail when DBOS runs it again.
                & checkpoints.error.is_(None),
            )
            .where(checkpoints.workflow_uuid == run_id)
            .order_by(checkpoints.function_id)
        )
        return rows.mappings().all()


@dataclass(frozen=True)
class RunArtifactLayout:
    """Where an AgentCall's bytes live on disk, by role. ``transcript`` is the
    rich agent rollout the UI shows (the stdout stream). ``stderr`` is the
    process stderr. ``output`` is the final structured output. ``prompt`` /
    ``metadata`` are the rendered prompt and run metadata. ``manifest`` is the
    capability manifest. It lists what Druks delivered to the call and what it
    skipped. Each path is ``call_dir / <fixed name>`` — always known. The file can
    still be missing."""

    transcript: Path
    stderr: Path
    output: Path
    prompt: Path
    metadata: Path
    manifest: Path


class AgentCall(Base, Uuid7Pk):
    __tablename__ = "agent_calls"
    __table_args__ = (
        Index("agent_calls_run_idx", "run_id"),
        Index("agent_calls_subscription_finished_idx", "subscription_id", "finished_at"),
        Index("agent_calls_finished_idx", "finished_at"),
        CheckConstraint(
            "(subscription_id IS NOT NULL) <> (api_key_id IS NOT NULL)",
            name="agent_calls_billing_source_check",
        ),
    )

    # Which model ran this row. start() records it at dispatch. A call then always
    # knows what ran it. Cost analysis reads it. The id can name no current harness
    # once ids churn.
    model: Mapped[str] = mapped_column(String)
    harness: Mapped[str | None] = mapped_column(String)
    # The run this LLM call ran in. ON DELETE CASCADE. A call never outlives it.
    run_id: Mapped[str] = mapped_column(ForeignKey("durable_runs.id", ondelete="CASCADE"))
    run: Mapped["Run"] = relationship(back_populates="agent_calls", lazy="joined")
    # Which agent (registry id: "scope", "implement", …) made this call — the
    # timeline's grouping label. An agent is what makes a call. There is no
    # unattributed one. start() writes the row from the registered agent's own id.
    agent: Mapped[str] = mapped_column(String)
    subscription_id: Mapped[str | None] = mapped_column(ForeignKey("vault.id", ondelete="RESTRICT"))
    api_key_id: Mapped[str | None] = mapped_column(ForeignKey("vault.id", ondelete="RESTRICT"))
    subscription: Mapped[VaultSecret | None] = relationship(
        lazy="selectin", foreign_keys=[subscription_id]
    )
    api_key: Mapped[VaultSecret | None] = relationship(lazy="selectin", foreign_keys=[api_key_id])

    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    started_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    status: Mapped[str] = mapped_column(default=AgentCallStatus.RUNNING.value)
    finished_at: Mapped[datetime | None]
    last_error: Mapped[str | None]
    # The classified failure's code, mirroring the run's failure_code.
    failure_code: Mapped[str | None] = mapped_column(default=None)
    cost_usd: Mapped[float | None]
    cost_metadata: Mapped[dict | None] = mapped_column(JSONB, default=None)
    # The VM this run executed on. Resolve via the sandbox service when needed
    # and treat 404 as a deleted host.
    sandbox_host_id: Mapped[str]

    @property
    def live_status(self) -> AgentCallStatus:
        # Unfinished: running while the run is live, abandoned once it is terminal.
        if self.finished_at:
            return AgentCallStatus(self.status)
        if self.run.is_active:
            return AgentCallStatus.RUNNING
        return AgentCallStatus.ABANDONED

    @property
    def ended_at(self) -> datetime | None:
        # A call that its run left running ended with the run, so its length is not exact.
        if self.live_status != AgentCallStatus.RUNNING:
            return self.finished_at or self.run.updated_at

    @property
    def token_usage(self) -> dict[str, int] | None:
        # Each harness reports tokens its own way. This is the one shape, and None
        # once a call reported nothing countable.
        return normalize_token_usage(self.cost_metadata)

    @property
    def artifact_dir(self) -> str:
        return str(get_settings().artifacts_dir / f"run-{self.run_id}")

    @property
    def call_dir(self) -> Path:
        return Path(self.artifact_dir) / self.id

    @property
    def artifact_layout(self) -> RunArtifactLayout:
        # The sandbox runner streams every run's stdout to stdout.jsonl no matter
        # which harness runs it. The layout never needs the model.
        call_dir = self.call_dir
        return RunArtifactLayout(
            transcript=call_dir / "stdout.jsonl",
            stderr=call_dir / "stderr.log",
            output=call_dir / "output.json",
            prompt=call_dir / "prompt.md",
            metadata=call_dir / "metadata.json",
            manifest=call_dir / "manifest.json",
        )

    def get_file_path(self, name: str) -> Path | None:
        # Safe-resolve a download path inside this call's dir. Block traversal.
        candidate = (self.call_dir / name).resolve()
        try:
            candidate.relative_to(self.call_dir.resolve())
        except ValueError:
            return
        return candidate if candidate.is_file() else None

    def get_stream_path(self, stream: Literal["stdout", "stderr"]) -> Path | None:
        layout = self.artifact_layout
        candidate = layout.transcript if stream == "stdout" else layout.stderr
        return candidate if candidate.exists() else None

    @classmethod
    async def start(
        cls,
        engine,
        *,
        call_id: str,
        run_id: str,
        model: str,
        harness: str,
        agent: str,
        host_id: str,
        subscription_id: str | None,
        api_key_id: str | None,
    ) -> None:
        # Record the call as RUNNING once the agent starts on its host, in a committed
        # transaction of its own. Its id names its on-disk transcript dir. The live step
        # then shows while the agent works. The running step's session will not commit
        # until it ends. Provisioning is not part of the call. The row only exists once
        # there is a host to run on.
        async with get_session(engine) as session:
            # A recovered step whose box is deleted re-runs with a fresh call id.
            # Abandon the prior attempt's RUNNING row so it does not linger as a
            # phantom live step. Only this agent's row: an after-agent hook
            # starts its agent while the hooked agent still runs.
            await session.execute(
                update(cls)
                .where(
                    cls.run_id == run_id,
                    cls.agent == agent,
                    cls.status == AgentCallStatus.RUNNING.value,
                )
                .values(status=AgentCallStatus.ABANDONED.value, finished_at=Base.utc_now())
            )
            session.add(
                cls(
                    id=call_id,
                    run_id=run_id,
                    agent=agent,
                    model=model,
                    harness=harness,
                    sandbox_host_id=host_id,
                    subscription_id=subscription_id,
                    api_key_id=api_key_id,
                )
            )
            await session.commit()

    @classmethod
    async def finish(cls, engine, *, call_id: str, result: "AgentResult") -> None:
        async with get_session(engine) as session:
            call = await session.get(cls, call_id)
            call.status = result.status.value
            call.started_at = result.started_at
            call.finished_at = Base.utc_now()
            call.last_error = result.last_error
            call.failure_code = result.error.code if result.error else ""
            call.cost_usd = result.cost_usd
            call.cost_metadata = result.cost_metadata
            await session.commit()

    @classmethod
    async def fail(
        cls,
        engine,
        *,
        call_id: str,
        error: BaseException,
        failure_code: str | None,
        cost_usd: float | None,
        cost_metadata: dict | None,
    ) -> None:
        # The run raised after the call started (a cancel, a refused result, or a crash
        # past the agent body). Close the row so it does not linger as a phantom step.
        async with get_session(engine) as session:
            call = await session.get(cls, call_id)
            call.status = AgentCallStatus.FAILED.value
            call.finished_at = Base.utc_now()
            call.last_error = str(error)
            call.failure_code = failure_code
            call.cost_usd = cost_usd
            call.cost_metadata = cost_metadata
            await session.commit()

    @classmethod
    async def get(cls, session: AsyncSession, agent_call_id: str) -> "AgentCall":
        call = await session.get(cls, agent_call_id)
        if not call:
            raise AgentCallNotFound(agent_call_id)
        return call

    @classmethod
    async def lookup_running(
        cls, session: AsyncSession, run_id: str, agent: str
    ) -> "AgentCall | None":
        # An agent's calls are sequential. At most one row is RUNNING: the call a
        # stopped process left on its box.
        return await session.scalar(
            select(cls).where(
                cls.run_id == run_id,
                cls.agent == agent,
                cls.status == AgentCallStatus.RUNNING.value,
            )
        )

    @classmethod
    async def lookup_limit_refusal(
        cls, session: AsyncSession, subscription: VaultSecret, model: str
    ) -> "AgentCall | None":
        """The last call of ``model`` on the subscription, when a usage limit refused it and
        the usage scrape shows that the limit has not reset. A new sign-in is free of the
        refusals and the scrapes of the one before it. A refusal holds for one hour. The next
        call then asks the provider again, because the person can have bought credits."""
        now = cls.utc_now()
        last_call = await session.scalar(
            select(cls)
            .where(
                cls.subscription_id == subscription.id,
                cls.model == model,
                cls.finished_at > max(subscription.updated_at, now - timedelta(hours=1)),
            )
            .order_by(cls.finished_at.desc())
            .limit(1)
        )
        if last_call and last_call.failure_code in (
            HarnessRateLimitError.code,
            HarnessUsageLimitError.code,
        ):
            scrape = await UsageScrape.latest_for(
                session, subscription.audience_name, subscription.account_id
            )
            if scrape and scrape.scraped_at >= subscription.updated_at:
                resets_at = scrape.get_limit_resets_at(model)
                if resets_at and resets_at > now:
                    return last_call

    @classmethod
    async def get_cost_for_run(cls, session: AsyncSession, run_id: str) -> float:
        statement = select(func.sum(cls.cost_usd)).where(cls.run_id == run_id)
        return await session.scalar(statement) or 0.0

    @classmethod
    async def list_costs(cls, session: AsyncSession, run_ids: Sequence[str]) -> dict[str, float]:
        """The cost of each run of ``run_ids`` that has a call, by run id."""
        costs = await session.execute(
            select(cls.run_id, func.coalesce(func.sum(cls.cost_usd), 0.0))
            .where(cls.run_id.in_(run_ids))
            .group_by(cls.run_id)
        )
        return dict(costs.all())

    @classmethod
    async def list_for_run(cls, session: AsyncSession, run_id: str) -> list["AgentCall"]:
        # Execution order — the same order Run.agent_calls loads.
        statement = select(cls).where(cls.run_id == run_id).order_by(cls.created_at, cls.id)
        return list(await session.scalars(statement))

    @classmethod
    async def list_for_subject(
        cls, session: AsyncSession, subject_app: str, subject_type: str, subject_id: str
    ) -> list["AgentCall"]:
        statement = (
            select(cls)
            .where(subject_filter(cls.run_id, subject_app, subject_type, subject_id))
            .order_by(cls.created_at, cls.id)
        )
        return list(await session.scalars(statement))

    async def record_cost(self, *, cost_usd: float | None, cost_metadata: dict | None) -> None:
        # ast-grep-ignore: rule-2 -- Zero is a reported cost. None means the harness reported none.
        if cost_usd is None and not cost_metadata:
            return
        # ast-grep-ignore: rule-2 -- Zero must replace an earlier cost too.
        if cost_usd is not None:
            self.cost_usd = cost_usd
        if cost_metadata:
            self.cost_metadata = cost_metadata
        await self.session.flush()


class Artifact(Base, Uuid7Pk):
    __tablename__ = "agent_call_artifacts"

    # Exactly one call makes an artifact, and reads reach it only through that call. It
    # is never a timeline query root. Cascade so that it never outlives its call.
    agent_call_id: Mapped[str] = mapped_column(
        ForeignKey("agent_calls.id", ondelete="CASCADE"), unique=True
    )
    kind: Mapped[str]
    title: Mapped[str]
    # Content lives in the call dir. The row points at the file by name.
    path: Mapped[str]

    @classmethod
    async def record(
        cls,
        session: AsyncSession,
        *,
        call_dir: Path,
        call_id: str,
        kind: str,
        title: str,
        content: str,
        event: dict[str, str],
    ) -> None:
        # Platform-owned: write a call's declared renderable output into its dir and
        # record the descriptor on the call's step session. Idempotent per call
        # (unique fk) so a replayed step never double-records.
        name = "artifact.md" if kind == "markdown" else "artifact.txt"
        call_dir.mkdir(parents=True, exist_ok=True)
        (call_dir / name).write_text(content)
        artifact_id = await session.scalar(
            pg_insert(cls)
            .values(agent_call_id=call_id, kind=kind, title=title, path=name)
            .on_conflict_do_nothing(index_elements=["agent_call_id"])
            .returning(cls.id)
        )
        if artifact_id and event:
            call = await AgentCall.get(session, call_id)
            run = call.run
            workflow = await Catalog.for_run(session, run)
            facts = {"agent_call_id": call.id, "artifact_id": artifact_id}
            if summary := event.get("summary"):
                facts["summary"] = summary
            await Event.emit(
                session,
                type=event["topic"],
                subject=await run.get_subject(),
                key=run.subject_key,
                run=run.id,
                kind=run.kind,
                facts=facts,
                app=workflow.app,
            )
        await session.flush()

    @classmethod
    async def get_for_call(cls, session: AsyncSession, call_id: str) -> "Artifact | None":
        return await session.scalar(select(cls).where(cls.agent_call_id == call_id))

    @classmethod
    async def get_latest_for_run(cls, session: AsyncSession, run_id: str) -> "Artifact | None":
        # The run's most recent renderable output, which one of its calls made. An
        # in-app review shows this beside its controls. Newest call wins. A retry
        # replays the finished steps of the run it forked. Their calls stay on that
        # run. The lookup reads the calls of every run in the fork chain.
        return await session.scalar(
            select(cls)
            .join(AgentCall, AgentCall.id == cls.agent_call_id)
            .where(AgentCall.run_id.in_(retry_chain(run_id)))
            # uuid7 ids are time-ordered. They break a created_at tie toward the newer call.
            .order_by(AgentCall.created_at.desc(), AgentCall.id.desc())
            .limit(1)
        )

    @classmethod
    async def list_for_run(cls, session: AsyncSession, run_id: str) -> list["Artifact"]:
        """The renderable outputs of the run's calls, oldest call first. Like
        ``get_latest_for_run``, it reads the calls of every run in the fork chain."""
        return list(
            await session.scalars(
                select(cls)
                .join(AgentCall, AgentCall.id == cls.agent_call_id)
                .where(AgentCall.run_id.in_(retry_chain(run_id)))
                .order_by(AgentCall.created_at, AgentCall.id)
            )
        )

    async def read_content(self) -> str:
        """The content in the directory of the artifact's call. Raises
        ArtifactContentMissing when the file is deleted or its name leads out of it."""
        call = await AgentCall.get(self.session, self.agent_call_id)
        path = call.get_file_path(self.path)
        if not path:
            raise ArtifactContentMissing(self.id)
        return path.read_text()
