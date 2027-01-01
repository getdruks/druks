from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import sqlalchemy
from dbos import DBOS, EnqueueOptions
from dbos import error as dbos_error
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Select,
    String,
    func,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    Mapped,
    aliased,
    column_property,
    mapped_column,
    relationship,
    selectinload,
)

from druks.accounts.models import Account
from druks.app_server.runs.retry import get_retry_position
from druks.chat.constants import POST_CANCEL_WORKFLOW
from druks.core.models import Uuid7Pk
from druks.database import get_session
from druks.durable.constants import (
    ANSWER_CLAIM_KEY,
    ANSWER_CLAIM_SECONDS,
    CALLED_INPUT_KEY,
    CALLER_FILE_CHANGED_FAILURE,
    FILE_CHANGED_FAILURE,
    LIVE_STATUSES,
    NOTIFICATIONS_QUEUE,
    RUN_QUEUE,
    STEP_CHANGED_WORKFLOW,
    SUBJECT_RUN_QUEUE,
    TASK_LENGTH,
    TASK_QUEUE,
    TICK_SUFFIX,
)
from druks.durable.dbos_state import (
    event_expression,
    is_dequeued,
    is_started_before,
    operation_outputs,
    retry_chain,
    retry_from_expression,
    started_by_expression,
    state_expression,
    subject_attribute_expression,
    subject_filter,
    updated_at_expression,
    workflow_status,
)
from druks.durable.engine import _step_engine, enqueue_in_transaction
from druks.durable.enums import (
    ACTIVE_STATES,
    OPEN_STATES,
    STOPPED_STATES,
    AgentCallStatus,
    RunState,
    WorkflowEvent,
)
from druks.durable.exceptions import AgentCallNotFound, ArtifactContentMissing
from druks.durable.schemas import get_display_label
from druks.events.models import Event
from druks.harnesses.artifacts import normalize_token_usage
from druks.models import Base
from druks.notifications.constants import (
    APP_CHANGED_WORKFLOW,
    CLOSE_WORKFLOW,
    REFRESH_STATUS_WORKFLOW,
)
from druks.redis import get_client
from druks.registry import get_app, get_workflow, iter_workflows
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.signals import publish
from druks.tracing import record_gate_wait

if TYPE_CHECKING:
    from druks.sandbox.datastructures import AgentResult
    from druks.workflows import Workflow


class Run(Base):
    __tablename__ = "durable_runs"
    __table_args__ = (
        Index(
            "durable_runs_conversation_idx",
            "conversation_id",
            postgresql_where=sqlalchemy.text("conversation_id IS NOT NULL"),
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
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    # Derived, never stored: DBOS owns whether the workflow is live. Every
    # SELECT (session.get() on a not-yet-loaded instance included) computes it
    # fresh. An already-loaded instance keeps what it read until its session expires it.
    # Read-only. An operator ends a run through cancel().
    state: Mapped[str] = column_property(state_expression(id, input_gate))
    # How the subject showed itself when this run started. Each SELECT of the row reads
    # it. Every event that the run writes then names it without a second lookup.
    subject_key: Mapped[str | None] = column_property(
        subject_attribute_expression(id, "subject_key")
    )
    retry_from: Mapped[str | None] = column_property(retry_from_expression(id))
    # The step that the run last pushed with set_run_phase, and when a timed one ends.
    # A run keeps its last phase after it stops running.
    phase: Mapped[str | None] = column_property(event_expression(id, "phase"))
    phase_ends_at: Mapped[datetime | None] = column_property(
        sqlalchemy.cast(event_expression(id, "phase_ends_at"), sqlalchemy.DateTime(timezone=True))
    )
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    account: Mapped[Account] = relationship(lazy="joined", foreign_keys=[account_id])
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
    schedule_item: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    started_by: Mapped[str | None] = column_property(started_by_expression(id, schedule_id))
    # The run's agent calls in execution order. Druks never lazy-loads them. The reads
    # that hand a row to the status or the timeline eager-load them in one query.
    agent_calls: Mapped[list["AgentCall"]] = relationship(
        back_populates="run", order_by="AgentCall.created_at, AgentCall.id", lazy="raise"
    )

    # When the run last changed — the newest of creation, the parked ask, and
    # DBOS's status write.
    updated_at: Mapped[datetime] = column_property(
        func.greatest(created_at, input_requested_at, updated_at_expression(id))
    )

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
    def workflow(self) -> "type[Workflow] | None":
        """The workflow this run is of, or None when no loaded app declares its kind."""
        return get_workflow(self.kind)

    @property
    def label(self) -> str:
        """The name of this run's workflow for a person. A run whose kind no loaded app
        declares keeps the words of its kind."""
        if self.workflow:
            return self.workflow.get_label()
        return get_display_label(self.kind)

    @property
    def app(self) -> str | None:
        """The name of the app that declares this run's workflow, or None for the workflow
        of a Workflow file or a Watcher file."""
        return self.workflow.app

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
        conversation_id: str | None = None,
        schedule_id: str | None = None,
        schedule_item: dict | None = None,
    ) -> None:
        # Idempotent: a scheduled run creates its row inside the (replayable) body.
        # A start that races its own retry must not double-insert.
        await session.execute(
            pg_insert(cls)
            .values(
                id=workflow_id,
                kind=kind,
                account_id=account_id,
                conversation_id=conversation_id,
                schedule_id=schedule_id,
                schedule_item=schedule_item,
            )
            .on_conflict_do_nothing()
        )

    @classmethod
    async def list_for_subject(
        cls,
        session: AsyncSession,
        subject_type: str,
        subject_id: str,
        kind: str | None = None,
        *,
        workflows: Sequence[str] | None = None,
        include_calls: bool = False,
        is_active: bool = False,
        started_before: datetime | None = None,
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
            .where(subject_filter(cls.id, subject_type, subject_id))
            .order_by(cls.created_at.desc(), cls.id.desc())
        )
        if kind:
            statement = statement.where(cls.kind == kind)
        # ast-grep-ignore: rule-2 -- An empty list permits no workflow. None permits all.
        if workflows is not None:
            statement = statement.where(cls.kind.in_(workflows))
        if is_active:
            statement = statement.where(cls.state.in_([state.value for state in ACTIVE_STATES]))
        if started_before:
            statement = statement.where(is_started_before(cls.id, started_before))
        if include_calls:
            statement = statement.options(selectinload(cls.agent_calls))
        return list(await session.scalars(statement.limit(limit)))

    @staticmethod
    async def list_inputs(run_ids: Sequence[str]) -> dict[str, dict]:
        """The input that each run started with, by run id."""
        inputs = {}
        if run_ids:
            workflows = await DBOS.list_workflows_async(
                workflow_ids=list(run_ids), load_input=True, load_output=False
            )
            # A run's workflow takes the subject, then the input.
            inputs = {workflow.workflow_id: workflow.input["args"][1] for workflow in workflows}
        return inputs

    @staticmethod
    async def list_outputs(run_ids: Sequence[str]) -> dict[str, dict]:
        """The output of each finished run that has one, by run id."""
        workflows = await DBOS.list_workflows_async(
            workflow_ids=list(run_ids), load_input=False, load_output=True
        )
        return {run.workflow_id: run.output for run in workflows if run.output}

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
        workflows: Sequence[str],
        waiting: bool = False,
    ) -> list["Run"]:
        """The visible runs in this agent's chats, optionally only those that need an answer."""
        # The chat models import the durable package. This import cannot be at the top.
        from druks.chat.models import Conversation  # noqa: PLC0415

        statement = (
            select(cls)
            .join(Conversation, Conversation.id == cls.conversation_id)
            .where(
                Conversation.agent_id == agent_id,
                Conversation.is_active,
                cls.kind.in_(workflows),
                cls.is_visible_to(account),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
            .options(selectinload(cls.agent_calls))
        )
        if waiting:
            open_runs = cls.get_open_subjects(
                workflows=workflows, include_subjectless=True, account=account
            )
            open_runs = open_runs.with_only_columns(open_runs.selected_columns.run_id).order_by(
                None
            )
            statement = statement.where(cls.id.in_(open_runs), cls.needs_answer_from(account))
        return list(await session.scalars(statement))

    @classmethod
    def needs_answer_from(cls, account: Account) -> sqlalchemy.ColumnElement:
        """The waiting rule of the Inbox, including unattended work of the default account."""
        return sqlalchemy.and_(
            cls.state == RunState.PARKED,
            cls.input_requested_at.is_not(None),
            cls.is_question_for(account, cls.input_request),
        )

    @classmethod
    def is_question_for(
        cls, account: Account, request: sqlalchemy.ColumnElement
    ) -> sqlalchemy.ColumnElement:
        """The same audience sees the question before and after the answer."""
        approver = request["approver"].as_string()
        return sqlalchemy.and_(
            cls.is_visible_to(account),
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
        workflows: Sequence[str],
        *,
        before: tuple[datetime, str] | None,
        limit: int,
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
                cls.kind.in_(workflows),
                question.type == WorkflowEvent.PARKED,
                Event.type == WorkflowEvent.RUNNING,
                Event.payload.has_key("result"),
                cls.is_question_for(account, request),
            )
        )

        if before:
            statement = statement.where(tuple_(Event.created_at, answer_id) < before)
        return statement.order_by(Event.created_at.desc(), answer_id.desc()).limit(limit)

    @classmethod
    def is_owned_by(cls, account: Account) -> sqlalchemy.ColumnElement:
        """Whether the run is the run of ``account``, or a run of the default account,
        which belongs to every operator. A run that starts with no operator takes the
        default account, which can be a service account that nobody signs in as."""
        return cls.account_id.in_(
            select(Account.id).where((Account.id == account.id) | Account.is_default)
        )

    @classmethod
    async def get_latest_for_subject(
        cls,
        session: AsyncSession,
        subject_type: str,
        subject_id: str,
        kind: str | None = None,
        *,
        gate: str | None = None,
        state: RunState | None = None,
        started_before: datetime | None = None,
        asked_before: datetime | None = None,
    ) -> "Run | None":
        """The run that speaks for the subject: the run that DBOS dequeued, else the
        newest run. A Python workflow holds at most one active run per subject (queue
        dedup), so its newest run speaks. A workflow whose runs wait in line holds one
        going run, and newer runs that wait or were replaced. ``gate`` narrows to the
        run parked on that gate, ``state`` to the runs in that state, ``started_before``
        to the runs that DBOS got before, and ``asked_before`` to the runs that asked
        their question before."""
        statement = (
            select(cls)
            .where(subject_filter(cls.id, subject_type, subject_id))
            .order_by(is_dequeued(cls.id).desc(), cls.created_at.desc(), cls.id.desc())
            .limit(1)
            .options(selectinload(cls.agent_calls))
        )
        if kind:
            statement = statement.where(cls.kind == kind)
        if gate:
            statement = statement.where(cls.input_gate == gate, cls.state == RunState.PARKED.value)
        if state:
            statement = statement.where(cls.state == state.value)
        if started_before:
            statement = statement.where(is_started_before(cls.id, started_before))
        if asked_before:
            statement = statement.where(cls.input_requested_at <= asked_before)
        return (await session.scalars(statement)).first()

    @classmethod
    async def get_status_runs_for_subjects(
        cls,
        session: AsyncSession,
        identities: list[tuple[str, str]],
        *,
        workflows: Sequence[str],
        account: Account | None,
    ) -> dict[tuple[str, str], "Run"]:
        """The status run of each subject among ``workflows``, keyed by its
        ``(subject_type, subject_id)``. Agent calls come with it. The status read
        needs the latest agent of every running row.

        ``get_status_runs`` picks the run that gives the subject its status."""
        status_runs = cls.get_status_runs(workflows, account, identities=identities)
        statement = (
            select(status_runs.c.subject_type, status_runs.c.subject_id, cls)
            .join_from(cls, status_runs, status_runs.c.run_id == cls.id)
            .options(selectinload(cls.agent_calls))
        )
        rows = await session.execute(statement)
        return {(found_type, found_id): run for found_type, found_id, run in rows}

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
        statement = (
            select(cls.id)
            .outerjoin(Conversation, Conversation.id == cls.conversation_id)
            .where(cls.id.in_(failed_run_ids), cls.is_visible_to(account), Conversation.is_active)
        )
        return set(await session.scalars(statement))

    @classmethod
    def get_status_runs(
        cls,
        workflows: Sequence[str],
        account: Account | None,
        *,
        identities: Sequence[tuple[str, str]] | None = None,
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
        ranked_runs = cls._get_ranked_runs(workflows, account)
        # ast-grep-ignore: rule-2 -- An empty list selects no subjects. None selects all.
        if identities is not None:
            columns = ranked_runs.selected_columns
            subject = tuple_(columns.subject_type, columns.subject_id)
            ranked_runs = ranked_runs.where(subject.in_(identities))
        runs = ranked_runs.subquery()
        run = runs.c
        identity = (run.subject_type, run.subject_id)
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
        cls, session: AsyncSession, workflows: Sequence[str], account: Account | None, limit: int
    ) -> dict[str, list["Run"]]:
        """The ``limit`` newest runs of each workflow of ``workflows`` that ``account``
        may see, newest first, keyed by kind, in one statement. A workflow with no record
        has no subject, so its newest run speaks for it."""
        ranked_runs = (
            select(
                cls.id.label("run_id"),
                func.row_number()
                .over(partition_by=cls.kind, order_by=(cls.created_at.desc(), cls.id.desc()))
                .label("rank"),
            )
            .where(cls.kind.in_(workflows), cls.is_visible_to(account))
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
        cls, session: AsyncSession, workflows: Sequence[str], account: Account | None, limit: int
    ) -> list["Run"]:
        """The ``limit`` newest runs of all ``workflows`` together that ``account`` may see,
        newest first."""
        statement = (
            select(cls)
            .where(cls.kind.in_(workflows), cls.is_visible_to(account))
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(limit)
        )
        return list(await session.scalars(statement))

    @classmethod
    async def list_latest_started_by(
        cls, session: AsyncSession, workflows: Sequence[str], account: Account
    ) -> dict[str, "Run"]:
        """The newest run of each workflow of ``workflows`` that ``account`` started by
        itself, keyed by kind. A schedule, an event with no ``actor`` and another workflow
        start a run for an account too. Run now does not record who pressed it."""
        runs = await session.scalars(
            select(cls)
            .join(workflow_status, workflow_status.c.workflow_uuid == cls.id)
            .where(
                cls.kind.in_(workflows),
                cls.account_id == account.id,
                cls.is_visible_to(account),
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
    async def list_waiting(cls, session: AsyncSession, kinds: Iterable[str]) -> list["Run"]:
        """The runs of ``kinds`` that wait for an answer, the oldest first."""
        statement = (
            select(cls)
            .where(
                cls.state == RunState.PARKED,
                cls.kind.in_(kinds),
                # A wait with no ask, such as for a webhook, stores JSON null.
                cls.input_request != JSONB.NULL,
            )
            .order_by(cls.id)
        )
        return list(await session.scalars(statement))

    @classmethod
    async def list_live_kinds(cls, session: AsyncSession) -> list[str]:
        """The kind of each run that can still go on."""
        return list(
            await session.scalars(
                select(cls.kind)
                .join(workflow_status, workflow_status.c.workflow_uuid == cls.id)
                .where(workflow_status.c.status.in_(LIVE_STATUSES))
                .distinct()
            )
        )

    @classmethod
    async def list_live_ticks(cls, session: AsyncSession) -> list[str]:
        """The name of each workflow and each task with a tick that can still go on. A tick
        that starts runs is no run itself."""
        names = await session.scalars(
            select(workflow_status.c.name)
            .where(
                workflow_status.c.status.in_(LIVE_STATUSES),
                workflow_status.c.name.endswith(TICK_SUFFIX, autoescape=True),
            )
            .distinct()
        )
        return [name.removesuffix(TICK_SUFFIX) for name in names]

    @classmethod
    async def list_changed(cls, session: AsyncSession) -> list["Run"]:
        """The live runs of a workflow of a file whose file changed or went away since the
        run started: the fingerprint that ``Workflow.start`` stamped on the run is not that
        of the loaded file. A run with no fingerprint is left out."""
        fingerprint = workflow_status.c.attributes["fingerprint"].as_string()
        rows = await session.execute(
            select(cls, fingerprint)
            .join(workflow_status, workflow_status.c.workflow_uuid == cls.id)
            .where(
                workflow_status.c.status.in_(LIVE_STATUSES),
                fingerprint.is_not(None),
            )
        )
        return [
            run
            for run, started_on in rows
            if not run.workflow or run.workflow._fingerprint != started_on
        ]

    @classmethod
    async def list_step_changed(cls, session: AsyncSession) -> list["Run"]:
        """The runs that failed in the last day, with no failure recorded, on a step that
        the code of their workflow no longer has at that place. A run that someone already
        retried is left out: its retry goes on."""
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
            workflows = await DBOS.list_workflows_async(
                workflow_ids=[run.id for run in runs], load_input=False
            )
            errors = {workflow.workflow_id: workflow.error for workflow in workflows}
            for run in runs:
                match errors[run.id]:
                    case dbos_error.DBOSUnexpectedStepError(inputs=(run.id, *_)):
                        step_changed_runs.append(run)
        return step_changed_runs

    @classmethod
    def open_subject_ids(cls, subject_type: str, *, workflows: Sequence[str]) -> Select:
        """The subjects of ``subject_type`` whose status run among ``workflows`` has not
        handed off, that run's most recent first — a subquery their own read composes.
        ``get_status_runs`` picks the run, so a subject is open when its status is.
        Cancelled work is not open: the person who cancelled it does not want it back in
        the list."""
        # The app server imports the workflows, which import this module.
        from druks.app_server.guards import check_runs_are_available  # noqa: PLC0415

        check_runs_are_available()
        status_runs = cls.get_status_runs(workflows, None)
        return (
            select(status_runs.c.subject_id)
            .where(
                status_runs.c.subject_type == subject_type,
                status_runs.c.state.in_([run_state.value for run_state in OPEN_STATES]),
            )
            .order_by(status_runs.c.created_at.desc())
        )

    @classmethod
    def _get_ranked_runs(
        cls,
        workflows: Sequence[str] | None,
        account: Account | None,
        *,
        include_subjectless: bool = False,
    ) -> Select:
        """The runs of each workflow, their rank on each subject and whether
        they need an answer from the caller.

        The run that DBOS took from the queue ranks first while it works or
        waits for an answer. Otherwise the newest start ranks first. The
        highest run id breaks ties. Each run without a subject ranks on its own."""
        needs_answer = cls.needs_answer_from(account) if account else sqlalchemy.false()
        state = state_expression(cls.id, cls.input_gate).label("state")
        attributes = workflow_status.c.attributes
        subject_type = attributes["subject_type"].as_string().label("subject_type")
        subject_id = attributes["subject_id"].as_string().label("subject_id")
        subject_key = attributes["subject_key"].as_string().label("subject_key")
        ranked_runs = select(
            subject_type,
            subject_id,
            subject_key,
            needs_answer.label("needs_answer"),
            cls.id.label("run_id"),
            cls.kind,
            cls.account_id,
            cls.failure,
            cls.created_at,
            cls.updated_at.label("updated_at"),
            cls.input_requested_at,
            func.left(cls.input_request["label"].as_string(), 240).label("request_label"),
            cls.input_request["presentation"].as_string().label("presentation"),
            cls.input_request["url"].as_string().label("request_url"),
            cls.input_request["approver"].as_string().label("approver"),
            state,
            func.row_number()
            .over(
                partition_by=(cls.kind, subject_type, func.coalesce(subject_id, cls.id)),
                order_by=(is_dequeued(cls.id).desc(), cls.created_at.desc(), cls.id.desc()),
            )
            .label("rank"),
        ).join_from(
            cls,
            workflow_status,
            workflow_status.c.workflow_uuid == cls.id,
            isouter=include_subjectless,
        )
        # ast-grep-ignore: rule-2 -- An empty list permits no workflow. None permits all.
        if workflows is not None:
            ranked_runs = ranked_runs.where(cls.kind.in_(workflows))
        if not include_subjectless:
            ranked_runs = ranked_runs.where(subject_id.is_not(None))
        return ranked_runs

    @classmethod
    def get_open_subjects(
        cls,
        *,
        workflows: Sequence[str] | None = None,
        states: Sequence[RunState] = OPEN_STATES,
        include_subjectless: bool = False,
        account: Account | None,
    ) -> Select:
        """Current runs per kind and subject that ``account`` sees, as
        ``is_visible_to`` says. The query ranks them before it filters by state."""
        ranked_runs = cls._get_ranked_runs(
            workflows, account, include_subjectless=include_subjectless
        )
        visible_runs = ranked_runs.where(cls.is_visible_to(account)).subquery()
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
            )
            .order_by(visible_runs.c.created_at.desc(), visible_runs.c.run_id.desc())
        )

    @classmethod
    def get_inbox_runs(cls, account: Account, workflows: Sequence[str]) -> sqlalchemy.Subquery:
        """The runs of ``workflows`` that the Inbox of ``account`` counts and lists:
        each question for them, and the work and the failures that ``is_owned_by``
        gives them."""
        runs = cls.get_open_subjects(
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
        for one account and for one item of a schedule. A task in words is the work of its
        chat, because each such task is a run of one workflow."""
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
                    cls.kind != RunTask.kind, newer.conversation_id == cls.conversation_id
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
        steps = await DBOS.list_workflow_steps_async(run_id, load_output=False)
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
        task = (await RunTask.list_tasks([self])).get(self.id)
        if not task:
            return
        words = " ".join(task["task"].split())
        if len(words) > TASK_LENGTH:
            words = words[: TASK_LENGTH - 1] + "…"
        if task["item"]:
            return f"{task['item']} · {words}"
        return words

    async def get_first_started_at(self) -> datetime:
        """When the first run of the retry chain started: this run, or the first run that
        it retries."""
        if self.retry_from:
            # A retry starts after the run that it retries. The first run is the oldest.
            return await self.session.scalar(
                select(func.min(Run.created_at)).where(Run.id.in_(retry_chain(self.id)))
            )
        return self.created_at

    async def get_since(self) -> datetime | None:
        """When the last run of the workflow on the same subject that finished first started.
        None when no run finished, or when this run has no subject."""
        if subject := await self.get_subject():
            finished_run = await Run.get_latest_for_subject(
                self.session,
                subject_type=subject["type"],
                subject_id=subject["id"],
                kind=self.kind,
                state=RunState.FINISHED,
            )
            if finished_run:
                return await finished_run.get_first_started_at()
        return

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
        ask = {
            "label": f"Review: {artifact.title}" if artifact else "Review",
            "artifact_id": artifact.id if artifact else None,
            **ask,
        }
        # A run of a workflow that its app no longer has has no app.
        app = self.workflow and self.workflow.app
        if app and (changed_at := get_app(app).get_change_since(self.input_requested_at)):
            ask["app_changed_at"] = changed_at.isoformat()
        return ask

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
    def _list_owned_kinds() -> list[str]:
        """The workflows whose runs work on a row of a class with an ``owner_id``. Only the
        owner starts a run on such a row, so the account of the run is the owner, also
        once the row is deleted."""
        return [workflow.kind for workflow in iter_workflows() if workflow._has_owned_rows()]

    async def is_hidden_from(self, account: Account | None) -> bool:
        """Whether ``is_visible_to`` hides the run from ``account``. A read of a hidden run
        answers as for a run that does not exist."""
        return not await self.session.scalar(
            select(Run.is_visible_to(account)).where(Run.id == self.id)
        )

    @classmethod
    def is_visible_to(cls, account: Account | None) -> sqlalchemy.ColumnElement:
        """The runs that ``account`` can see, which is None for a person with no account.
        Only its own account sees a run that works on a row of one account, a run that
        writes the text of an agent for the editor, a review of a conversation for a lesson
        of its agent, or a task of a private agent or of a draft. Another workflow that a
        private agent starts can concern more people, such as an approver, so the agent
        hides none of its runs."""
        # Agents, chat and services import the durable package.
        from druks.agents.enums import AgentKind  # noqa: PLC0415
        from druks.agents.models import Agent  # noqa: PLC0415
        from druks.chat.models import Conversation  # noqa: PLC0415
        from druks.chat.workflows import (  # noqa: PLC0415
            DraftAgent,
            ImproveInstructions,
            ProposeLesson,
            RunTask,
        )
        from druks.services import Connection  # noqa: PLC0415

        personal_kinds = [
            *cls._list_owned_kinds(),
            DraftAgent.kind,
            ImproveInstructions.kind,
            ProposeLesson.kind,
        ]
        # A watcher can poll a card and the sign-in of a person under the same kind. Only
        # that person sees the poll of the sign-in.
        watcher_kinds = [workflow.kind for workflow in iter_workflows() if workflow.watcher]
        subject_type = subject_attribute_expression(cls.id, "subject_type")

        is_from_private_agent = (
            select(Conversation.id)
            .join(Agent, Agent.id == Conversation.agent_id)
            .where(
                Conversation.id == cls.conversation_id,
                sqlalchemy.or_(Agent.is_private, Agent.kind == AgentKind.DRAFT),
            )
            .correlate(cls)
            .exists()
        )
        return sqlalchemy.or_(
            cls.account_id == (account.id if account else None),
            sqlalchemy.and_(
                cls.kind.not_in(personal_kinds),
                sqlalchemy.or_(
                    cls.kind.not_in(watcher_kinds),
                    subject_type.is_distinct_from(Connection.subject_type),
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

    async def queue_app_change(self) -> None:
        """Queue the line that the app changed for the messages that ask the question this
        run is parked on, in the session's transaction. The fixed id makes a repeat a no-op,
        so people hear it once."""
        parked_at = self.input_requested_at.isoformat()
        options: EnqueueOptions = {
            "workflow_name": APP_CHANGED_WORKFLOW,
            "queue_name": NOTIFICATIONS_QUEUE,
            "workflow_id": f"{APP_CHANGED_WORKFLOW}:{self.id}:{parked_at}",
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
        claim = ANSWER_CLAIM_KEY.format(run=self.id, parked_at=self.input_requested_at.isoformat())
        if not await get_client().set(claim, "1", nx=True, ex=ANSWER_CLAIM_SECONDS):
            return False
        await DBOS.send_async(
            self.id, fields, topic=self.input_gate, idempotency_key=self.answer_key
        )
        return True

    @property
    def answer_key(self) -> str:
        # The idempotency key names the parked round the resumer read (each park
        # stamps a fresh input_requested_at beside the gate). One round admits one
        # reply. DBOS keeps a consumed notification under its key. A duplicate —
        # concurrent or late — collapses against it instead of buffering FIFO on
        # the topic and ghost-resuming the gate's next round with a stale answer.
        return f"{self.input_gate}:{self.input_requested_at}"

    async def get_subject(self) -> dict[str, str] | None:
        # Workflow.start() stamps it. A run with no subject has none, and its attributes
        # can still hold its depth.
        attributes = await self.session.scalar(
            select(workflow_status.c.attributes).where(workflow_status.c.workflow_uuid == self.id)
        )
        if attributes and "subject_type" in attributes:
            return {"type": attributes["subject_type"], "id": attributes["subject_id"]}
        return

    async def get_step_change(self) -> dbos_error.DBOSUnexpectedStepError | None:
        """The error that ended this run's replay on a step that the code of its workflow
        no longer has at that place. A parent that waited for such a run carries the
        error of the other run: it is not its own."""
        match (await DBOS.get_workflow_status_async(self.id)).error:
            case dbos_error.DBOSUnexpectedStepError(inputs=(self.id, *_)) as error:
                return error
        return

    async def record_step_change(self) -> None:
        """Queue the record of this run's failure on a changed step, once."""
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
        await DBOS.cancel_workflow_async(self.id)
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
                WorkflowEvent.CANCELLED,
                subject=subject,
                kind=self.kind,
                failure=failure,
            )
            if is_operator_stop:
                await Event.emit(
                    self.session,
                    type=WorkflowEvent.CANCELLED,
                    subject=subject,
                    key=key,
                    run=self.id,
                    kind=self.kind,
                    facts={"failure": failure},
                    app=self.workflow.app if self.workflow else None,
                )
        steps = await DBOS.list_workflow_steps_async(self.id, load_output=False)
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
                    subject_attribute_expression(Run.id, "subject_type").is_(None),
                )
                .execution_options(populate_existing=True)
            )
        )
        inputs = await Run.list_inputs([run.id for run in called_runs])
        called_failure = failure
        # The file of a called run did not change.
        if failure == FILE_CHANGED_FAILURE:
            called_failure = CALLER_FILE_CHANGED_FAILURE
        for called_run in called_runs:
            # A start with no wait for its result, such as a listener, has no mark.
            if inputs[called_run.id].get(CALLED_INPUT_KEY):
                await called_run.cancel(
                    failure=called_failure,
                    from_conversation_id=from_conversation_id,
                    is_operator_stop=is_operator_stop,
                )

    async def retry(self) -> str:
        steps = await DBOS.list_workflow_steps_async(self.id)
        # A failed attempt does not choose the start when a later attempt of the same step
        # finished. The body can refuse a step's result. Then no step failed. The fork
        # goes to the workflow's last own step. A lifecycle step replays the old run's record.
        finished_ids = {
            step["function_name"]: step["function_id"] for step in steps if not step["error"]
        }
        failed_steps = [
            step
            for step in steps
            if step["error"] and finished_ids.get(step["function_name"], 0) < step["function_id"]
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
        replacement_children = {}
        step_change = await self.get_step_change()
        # The steps of a run of the app server are its calls, ``<kind>.<position>``. Its retry
        # calls again, so it also starts again a run that it waited for.
        if calls := [
            step
            for step in own_steps
            if step["function_name"].removeprefix(f"{self.kind}.").isdigit()
        ]:
            own_names = {step["function_name"] for step in own_steps}
            position = get_retry_position(
                [call["output"] for call in calls],
                failed_operations={
                    position
                    for position in range(len(calls))
                    if f"{self.kind}.{position}.error" in own_names
                },
            )
            start_step = calls[position]["function_id"]
            if step_change:
                # The replay stops again at a changed step that the fork keeps.
                start_step = min(start_step, step_change.inputs[1])
        elif step_change:
            # A replay that met a changed step goes on from that step, on the new code. The
            # steps before it keep their results.
            start_step = step_change.inputs[1]
        elif waits:
            # The run stopped while it waited for runs that it started. The fork goes to
            # the first wait and keeps each start, so a run that finished keeps its
            # result. DBOS gives a kept start the id of another run only at the fork, so
            # each run that did not finish starts again before it.
            start_step = waits[0]["function_id"]
            for wait in waits:
                if wait["error"]:
                    child = wait["child_workflow_id"]
                    replacement = await DBOS.fork_workflow_async(child, 1, queue_name=RUN_QUEUE)
                    replacement_children[child] = replacement.workflow_id
        # A run in a line retries in its line, so that a start during the retry waits.
        partition_key = await self.session.scalar(
            select(workflow_status.c.queue_partition_key).where(
                workflow_status.c.workflow_uuid == self.id
            )
        )
        handle = await DBOS.fork_workflow_async(
            self.id,
            start_step,
            queue_name=SUBJECT_RUN_QUEUE if partition_key else RUN_QUEUE,
            queue_partition_key=partition_key,
            replacement_children=replacement_children,
        )
        workflow_id = handle.workflow_id
        async with get_session(_step_engine()) as session:
            await Run.create_row(
                session,
                workflow_id=workflow_id,
                kind=self.kind,
                account_id=self.account_id,
                conversation_id=self.conversation_id,
                schedule_id=self.schedule_id,
                schedule_item=self.schedule_item,
            )
            # A stop finds a run that waits in the queue only by its row.
            for replaced_run in await session.scalars(
                select(Run).where(Run.id.in_(list(replacement_children)))
            ):
                await Run.create_row(
                    session,
                    workflow_id=replacement_children[replaced_run.id],
                    kind=replaced_run.kind,
                    account_id=replaced_run.account_id,
                    conversation_id=replaced_run.conversation_id,
                )
                # The new run takes no step from the old one, so it starts on the file that
                # is loaded now. DBOS copied the fingerprint of the old file.
                workflow = replaced_run.workflow
                if workflow and workflow._fingerprint:
                    await DBOS.update_workflow_attributes_async(
                        replacement_children[replaced_run.id],
                        {"fingerprint": workflow._fingerprint},
                        merge=True,
                    )
            # The fork reuses the steps that reported. It takes their status message.
            options: EnqueueOptions = {
                "workflow_name": REFRESH_STATUS_WORKFLOW,
                "queue_name": NOTIFICATIONS_QUEUE,
                "workflow_id": f"{REFRESH_STATUS_WORKFLOW}:{self.id}:{workflow_id}",
            }
            await enqueue_in_transaction(session, options, workflow_id)
            await session.commit()
        # The fork reuses the steps that parked, and the step that made the conversation
        # of the run. The fork can write its row first, so the row takes both facts from
        # here.
        async with get_session(_step_engine()) as session:
            await session.execute(
                update(Run)
                .where(Run.id == workflow_id)
                .values(
                    input_requested_at=func.coalesce(
                        Run.input_requested_at, self.input_requested_at
                    ),
                    conversation_id=func.coalesce(Run.conversation_id, self.conversation_id),
                )
            )
            await session.commit()
        subject = await self.get_subject()
        if subject:
            if caller := await Account.get_current(self.session):
                await Event.emit(
                    self.session,
                    type=WorkflowEvent.RETRIED,
                    subject=subject,
                    key=self.subject_key,
                    run=workflow_id,
                    kind=self.kind,
                    facts={"person": caller.username},
                    app=self.app,
                )
            await publish(
                WorkflowEvent.RETRIED,
                subject=subject,
                kind=self.kind,
                run=workflow_id,
            )
        return workflow_id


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
        cls, session: AsyncSession, subject_type: str, subject_id: str
    ) -> list["AgentCall"]:
        statement = (
            select(cls)
            .where(subject_filter(cls.run_id, subject_type, subject_id))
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
                app=run.app,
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
