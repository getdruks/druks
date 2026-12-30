import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import column_property, registry

from druks.durable.constants import EARLIER_RUN_EVENT
from druks.durable.enums import RunState

# DBOS keeps its bookkeeping in this schema of the app database (init_dbos
# points the system URL at it), so a run's state is one correlated read away.
DBOS_SYSTEM_SCHEMA = "dbos"

# Read-only handle on the columns the derivation and subject keying need; DBOS
# owns and migrates the real table. NOTE: DBOS workflow_status GC/retention must
# stay off — a purged workflow row derives as orphaned and falls out of its
# subject's timeline.
workflow_status = sa.Table(
    "workflow_status",
    sa.MetaData(schema=DBOS_SYSTEM_SCHEMA),
    sa.Column("workflow_uuid", sa.String, primary_key=True),
    sa.Column("status", sa.String),
    sa.Column("schedule_name", sa.String),
    sa.Column("created_at", sa.BigInteger),
    sa.Column("started_at_epoch_ms", sa.BigInteger),
    sa.Column("completed_at", sa.BigInteger),
    sa.Column("updated_at", sa.BigInteger),
    sa.Column("attributes", JSONB),
    sa.Column("queue_name", sa.String),
    sa.Column("deduplication_id", sa.String),
    sa.Column("queue_partition_key", sa.String),
    sa.Column("forked_from", sa.String),
    sa.Column("parent_workflow_id", sa.String),
)

# Read-only handle on the steps that a run recorded. DBOS owns and migrates the real table.
# It pickles the error of a step, so Druks reads only whether there is one.
operation_outputs = sa.Table(
    "operation_outputs",
    sa.MetaData(schema=DBOS_SYSTEM_SCHEMA),
    sa.Column("workflow_uuid", sa.String),
    sa.Column("function_id", sa.Integer),
    sa.Column("function_name", sa.String),
    sa.Column("error", sa.Text),
    sa.Column("child_workflow_id", sa.String),
    sa.Column("started_at_epoch_ms", sa.BigInteger),
)

# Read-only handle on the events a run sets, such as its live phase. DBOS owns and
# migrates the real table.
workflow_events = sa.Table(
    "workflow_events",
    sa.MetaData(schema=DBOS_SYSTEM_SCHEMA),
    sa.Column("workflow_uuid", sa.String),
    sa.Column("key", sa.String),
    sa.Column("value", sa.Text),
    sa.Column("serialization", sa.String),
)


# The class has a registry of its own. An alias sets up every model of its registry, and
# Run makes one before all the models of Druks are loaded.
@registry().mapped
class WorkflowStatus:
    """The row that DBOS keeps for a run, and what Druks reads from it."""

    __table__ = workflow_status

    # The attributes that Workflow.start() recorded when the run started.
    subject_app = column_property(workflow_status.c.attributes["subject_app"].as_string())
    subject_type = column_property(workflow_status.c.attributes["subject_type"].as_string())
    subject_id = column_property(workflow_status.c.attributes["subject_id"].as_string())
    subject_key = column_property(workflow_status.c.attributes["subject_key"].as_string())
    # DBOS stamps updated_at in epoch milliseconds; convert so it compares
    # against our timestamptz columns.
    written_at = column_property(sa.func.to_timestamp(workflow_status.c.updated_at / 1000.0))
    # Whether DBOS took the run from the queue of its subject, and the run has not
    # finished, also while it is parked. Only a workflow whose runs wait in line uses that
    # queue. Its dequeued run speaks for the subject over a newer run that waits. Without
    # the coalesce a NULL status gives NULL, which sorts before a dequeued run.
    is_dequeued = column_property(
        sa.func.coalesce(
            workflow_status.c.queue_partition_key.is_not(None)
            & (workflow_status.c.status == "PENDING"),
            False,
        )
    )

    @classmethod
    def get_run_state(cls, input_gate: sa.ColumnElement) -> sa.ColumnElement:
        # The run's state IS the DBOS workflow's, projected onto our vocabulary; the
        # one fact DBOS can't know — parked on a gate — splits PENDING. A NULL status
        # means enqueued, not yet running: scheduled. ELSE keeps a future DBOS status
        # from crashing reads; it reads as running until mapped.
        status = cls.status
        return sa.case(
            # A run's row commits with or after its workflow's, and only the one of a retry a
            # moment before. So a missing workflow row is deleted for good (DBOS system tables
            # wiped): the run will never start.
            (cls.workflow_uuid.is_(None), RunState.ORPHANED.value),
            (status.is_(None) | status.in_(("ENQUEUED", "DELAYED")), RunState.SCHEDULED.value),
            ((status == "PENDING") & input_gate.is_not(None), RunState.PARKED.value),
            (status == "PENDING", RunState.RUNNING.value),
            (status == "SUCCESS", RunState.FINISHED.value),
            (status.in_(("ERROR", "MAX_RECOVERY_ATTEMPTS_EXCEEDED")), RunState.FAILED.value),
            (status == "CANCELLED", RunState.CANCELLED.value),
            else_=RunState.RUNNING.value,
        )

    @classmethod
    def get_started_by(cls, schedule_id: sa.ColumnElement) -> sa.ColumnElement:
        """What started the run: a schedule, a watcher, a webhook or a workflow. NULL when a
        person did, and for a run that a cron's dispatch() or a row's timer started, which
        only an app has. It does not decide the logins of the browser of a run. The mark of a
        run that no person stands behind decides them. A start sets the mark when nothing
        names an account, so the run falls back to the default account. A run copies the mark
        of the run that started it, and a retry keeps it."""
        # DBOS gives the run of Run now an id that starts this way.
        is_run_now = sa.func.starts_with(
            cls.workflow_uuid, "sched-" + cls.schedule_name + "-trigger-"
        )
        return sa.case(
            # A person starts both. A retry copies the attributes of the first run.
            (cls.forked_from.is_not(None) | is_run_now, None),
            (cls.schedule_name.is_not(None) | schedule_id.is_not(None), "schedule"),
            else_=cls.attributes["started_by"].as_string(),
        )

    @classmethod
    def select_for_run(cls, run_id: sa.ColumnElement, value: sa.ColumnElement) -> sa.ScalarSelect:
        """``value`` from the row of the run ``run_id``, as a subquery."""
        return (
            sa.select(value)
            .where(cls.workflow_uuid == run_id)
            .correlate_except(cls)
            .scalar_subquery()
        )


def subject_filter(
    run_id: sa.ColumnElement, subject_app: str, subject_type: str, subject_id: str
) -> sa.ColumnElement:
    # "This run is about that subject" — the predicate every runs-for-a-subject
    # query composes, reading the attributes stamped at start(). A fresh alias
    # per call keeps it apart from a workflow_status that the query itself joins.
    subject_workflow = workflow_status.alias()
    return (
        sa.select(subject_workflow.c.workflow_uuid)
        .where(
            subject_workflow.c.workflow_uuid == run_id,
            subject_workflow.c.attributes["subject_app"].as_string() == subject_app,
            subject_workflow.c.attributes["subject_type"].as_string() == subject_type,
            subject_workflow.c.attributes["subject_id"].as_string() == subject_id,
        )
        .exists()
    )


def latest_invocations(schedule_names: list[str], limit: int) -> sa.Select:
    """The newest invocations of each schedule, newest first. It includes manual triggers.
    The tick of a workflow on a record also gives its event ``rows``: what it did with
    each row. A tick that started nothing, because it must not overlap an earlier run,
    gives that run: its event ``earlier_run``."""
    # DBOS indexes schedule_name. It does not index the workflow name.
    ranked = (
        sa.select(
            workflow_status.c.schedule_name,
            workflow_status.c.workflow_uuid.label("run"),
            workflow_status.c.status,
            sa.func.to_timestamp(workflow_status.c.created_at / 1000.0).label("created_at"),
            sa.func.to_timestamp(workflow_status.c.started_at_epoch_ms / 1000.0).label(
                "started_at"
            ),
            sa.func.to_timestamp(workflow_status.c.completed_at / 1000.0).label("finished_at"),
            sa.func.row_number()
            .over(
                partition_by=workflow_status.c.schedule_name,
                order_by=(
                    workflow_status.c.created_at.desc(),
                    workflow_status.c.workflow_uuid.desc(),
                ),
            )
            .label("position"),
        )
        .where(workflow_status.c.schedule_name.in_(schedule_names))
        .subquery()
    )
    return (
        sa.select(
            ranked,
            sa.cast(event_expression(ranked.c.run, "rows"), JSONB).label("rows"),
            event_expression(ranked.c.run, EARLIER_RUN_EVENT).label("earlier_run"),
        )
        .where(ranked.c.position <= limit)
        .order_by(ranked.c.schedule_name, ranked.c.position)
    )


def event_expression(run_id: sa.ColumnElement, key: str) -> sa.ColumnElement:
    """The text of the event ``key`` that this run set as portable JSON."""
    # SQL cannot read DBOS's default pickle, so the read skips a pickled value.
    value = sa.cast(workflow_events.c.value, JSONB).op("#>>", return_type=sa.Text)(
        sa.literal_column("'{}'")
    )
    return (
        sa.select(value)
        .where(
            workflow_events.c.workflow_uuid == run_id,
            workflow_events.c.key == key,
            workflow_events.c.serialization == "portable_json",
        )
        .correlate_except(workflow_events)
        .scalar_subquery()
    )


def retry_chain(run_id: str) -> sa.Select:
    """The run's id and the id of every run it was forked from, back to the first."""
    chain = sa.select(sa.literal(run_id, sa.String).label("run_id")).cte(recursive=True)
    chain = chain.union_all(
        sa.select(workflow_status.c.forked_from).where(
            workflow_status.c.workflow_uuid == chain.c.run_id,
            workflow_status.c.forked_from.is_not(None),
        )
    )
    return sa.select(chain.c.run_id)
