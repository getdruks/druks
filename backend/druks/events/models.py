from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from druks.models import Base, StoredSubject
from druks.registry import get_app_name, get_workflow
from druks.signals import publish

if TYPE_CHECKING:
    from druks.accounts.models import Account
    from druks.apps import App
    from druks.durable.datastructures import Subject


# What the runtime of a manifest file records for the feed about its own steps. Each says
# what a step did to the row, or repeats the answer of a person, so it is no line of
# SubjectActivity.
TECHNICAL_FACTS = (
    "fields.written",
    "step.skipped",
    "workflow.not_started",
    "changes.requested",
    "run.stopped",
)


class TransactionId(UserDefinedType[int]):
    cache_ok = True

    def get_col_spec(self, **kwargs: Any) -> str:
        return "xid8"


class Snapshot(UserDefinedType[str]):
    cache_ok = True

    def get_col_spec(self, **kwargs: Any) -> str:
        return "pg_snapshot"


class Event(Base):
    """Recorded workflow and domain facts, keyed to their subject."""

    __tablename__ = "events"
    # Newest-per-subject is the history/dashboard rollup; the feed orders on the
    # monotonic pk.
    __table_args__ = (
        sa.Index("events_subject_idx", "subject_type", "subject_id", "created_at"),
        sa.Index("events_xid_idx", "xid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    xid: Mapped[int] = mapped_column(
        TransactionId(), server_default=sa.text("pg_current_xact_id()")
    )
    type: Mapped[str]
    subject_id: Mapped[str | None] = mapped_column(default=None)
    # What the event is about (a work item, a signal), supplied by the caller.
    # Opaque here: the log keys events without knowing the subject.
    subject_type: Mapped[str | None] = mapped_column(default=None)
    # How the subject showed itself when the event was written — the feed labels
    # rows without ever loading a subject. Absent exactly when the subject is.
    subject_key: Mapped[str | None] = mapped_column(default=None)
    app: Mapped[str | None] = mapped_column(default=None)
    # Append-only, so creation time is the event time. No updated_at.
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    @classmethod
    def select_activity(
        cls, app: str, subjects: Sequence[tuple[str, str]], limit: int
    ) -> sa.Select[tuple["Event"]]:
        """The newest ``limit`` facts of ``subjects`` in ``app`` that say what a person did,
        what failed, or what a workflow announced with a ``summary``. ``TECHNICAL_FACTS``
        are left out here, so that they take no place of the limit."""
        facts = cls.payload
        is_question = sa.and_(
            cls.type == "workflow.parked",
            facts["input_request"]["presentation"].astext == "in_app",
        )
        is_answer = sa.and_(
            cls.type == "workflow.running", facts["result"]["answered_by"].astext != ""
        )
        is_start_by_a_person = sa.and_(
            cls.type.in_(("workflow.scheduled", "workflow.retried")),
            facts["person"].astext.is_not(None),
        )
        is_announced = sa.and_(
            facts["summary"].astext != "",
            # Only a workflow has a label for the line.
            facts["kind"].astext.is_not(None),
            cls.type.not_in(TECHNICAL_FACTS),
        )
        return (
            sa.select(cls)
            .where(
                cls.app == app,
                sa.tuple_(cls.subject_type, cls.subject_id).in_(subjects),
                sa.or_(
                    cls.type == "workflow.failed",
                    is_question,
                    is_answer,
                    is_start_by_a_person,
                    is_announced,
                ),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(limit)
        )

    def get_activity_line(self) -> dict:
        """The line of ``SubjectActivity`` for this fact, one that ``select_activity``
        gave: ``when``, ``text``, a ``mark`` that says who acted, the ``note`` of an
        answer, and the ``workflow`` that announced a fact."""
        # The models of durable import this module.
        from druks.durable.schemas import get_display_label

        facts = self.payload
        line = {"when": self.created_at.isoformat(), "mark": "app"}
        workflow = get_workflow(facts["kind"])
        if self.type == "workflow.failed":
            return line | {"text": facts["failure"], "mark": "failure"}
        if self.type == "workflow.parked":
            if facts["input_request"].get("approves"):
                return line | {"text": "Druks asked for approval."}
            return line | {"text": "Druks asked a question."}
        if self.type == "workflow.running":
            answer = facts["result"]
            person = answer["answered_by"]
            record = get_display_label(self.subject_type).lower()
            if workflow and workflow.manifest and workflow.manifest.record:
                record = workflow.records[workflow.manifest.record].get_label().lower()
            # A gate of an app has the fields of its own class, with or without an action.
            action = answer.get("action")
            # A review of a Python app approves with its own action.
            is_approval = facts.get("approves") or action == "approve"
            if action == "request_changes":
                text = f"{person} requested changes."
            elif is_approval and action == "stop":
                text = f"{person} rejected the {record}."
            elif is_approval:
                text = f"{person} approved the {record}."
            elif action == "stop":
                text = f"{person} stopped the work."
            else:
                text = f"{person} answered."
            return line | {"text": text, "mark": "person", "note": answer.get("note", "")}
        label = get_display_label(facts["kind"])
        if workflow:
            label = workflow.get_label()
        if self.type in ("workflow.scheduled", "workflow.retried"):
            return line | {"text": f"{facts['person']} started {label}.", "mark": "person"}
        return line | {"text": facts["summary"], "workflow": label}

    @classmethod
    def get_history(
        cls,
        *,
        apps: "Sequence[type[App]]",
        account: "Account | None",
        app: str | None = None,
        search: str | None = None,
        topic: str | None = None,
        from_at: datetime | None = None,
        until: datetime | None = None,
    ) -> sa.Select[tuple["Event"]]:
        """The recorded Activity that matches these filters, as a query. Search reads the
        recorded key literally; from is inclusive and until is exclusive. Only the
        Activity of ``apps`` matches. The Activity of a row of a class with an
        ``owner_id`` matches only if ``account`` owns the row. When the row is gone,
        nobody sees its Activity."""
        owners = [owner for owner in apps if not owner.builtin]
        statement = sa.select(cls).where(cls.app.in_([owner.name for owner in owners]))
        for owner in owners:
            for subject in owner.subjects():
                # A SQL expression has no truth value.
                # ast-grep-ignore: rule-2
                if subject.owner_id is not None:
                    statement = statement.where(
                        sa.or_(
                            cls.app != owner.name,
                            cls.subject_type.is_distinct_from(subject.subject_type),
                            subject.is_owned_by(cls.subject_id, account),
                        )
                    )
        if app:
            statement = statement.where(cls.app == app)
        if search and search.strip():
            statement = statement.where(cls.subject_key.icontains(search.strip(), autoescape=True))
        if topic:
            statement = statement.where(cls.type == topic)
        if from_at:
            statement = statement.where(cls.created_at >= from_at)
        if until:
            statement = statement.where(cls.created_at < until)
        return statement

    @classmethod
    async def get_cursor(cls, session: AsyncSession, cursor: str | None = None) -> str:
        """The snapshot a live stream continues from: ``cursor`` once Postgres accepts
        it, or the current snapshot."""
        snapshot = sa.func.coalesce(sa.cast(cursor, Snapshot()), sa.func.pg_current_snapshot())
        return await session.scalar(sa.select(snapshot.cast(sa.Text)))

    @classmethod
    def committed_after(cls, cursor: str) -> sa.ColumnElement[bool]:
        """The rows the snapshot ``cursor`` did not see, including the ones whose
        transaction was still running when it was taken."""
        snapshot = sa.cast(cursor, Snapshot())
        # Everything below xmin is visible, so the index range starts there.
        return sa.and_(
            cls.xid >= sa.func.pg_snapshot_xmin(snapshot),
            sa.not_(sa.func.pg_visible_in_snapshot(cls.xid, snapshot)),
        )

    @classmethod
    async def emit(
        cls,
        session: AsyncSession,
        *,
        type: str,
        subject: dict[str, Any] | None = None,
        key: str | None = None,
        run: str | None = None,
        kind: str | None = None,
        facts: dict[str, Any] | None = None,
        app: str | None = None,
    ) -> None:
        """Record the work identity, the run, and the announced facts in this transaction."""
        # The durable package imports this module.
        from druks.durable.exceptions import WorkflowError

        subject = subject or {}
        facts = facts or {}
        recorded = {"run": run, "kind": kind}
        if taken := recorded.keys() & facts.keys():
            raise WorkflowError(f"{type} facts {sorted(taken)} belong to Druks. Rename them.")
        session.add(
            cls(
                type=type,
                subject_type=subject.get("type"),
                subject_id=str(subject["id"]) if "id" in subject else None,
                subject_key=key or None,
                app=app,
                payload={**facts, **{name: value for name, value in recorded.items() if value}},
            )
        )
        await session.flush()

    @classmethod
    async def announce(
        cls,
        session: AsyncSession,
        subject: "Subject | StoredSubject",
        topic: str,
        facts: dict[str, Any],
    ) -> None:
        """Record a subject's domain fact and notify subscribers, in the session's
        transaction. A failing subscriber rolls the domain change back with it."""
        # The durable package imports this module.
        from druks.durable.exceptions import WorkflowError

        try:
            app = get_app_name(type(subject).__module__)
        except LookupError:
            raise WorkflowError(
                f"{type(subject).__module__} declares subject {type(subject).__name__} outside "
                "every app package. Declare it in a module of the app's package, and "
                "import that module after the App class."
            ) from None
        await cls.emit(
            session,
            type=topic,
            subject=subject.identity,
            key=subject.key,
            facts=facts,
            app=app,
        )
        await publish(topic, subject=subject.identity, **facts)
