from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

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
    sa.Column("name", sa.String),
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
operation_outputs = sa.Table(
    "operation_outputs",
    sa.MetaData(schema=DBOS_SYSTEM_SCHEMA),
    sa.Column("workflow_uuid", sa.String),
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


def subject_filter(
    run_id: sa.ColumnElement, subject_type: str, subject_id: str
) -> sa.ColumnElement:
    # "This run is about that subject" — the predicate every runs-for-a-subject
    # query composes, reading the attributes stamped at start(). A fresh alias
    # per call keeps it independent of the state/updated_at subqueries, which
    # claim the bare workflow_status table via correlate_except.
    subject_workflow = workflow_status.alias()
    return (
        sa.select(subject_workflow.c.workflow_uuid)
        .where(
            subject_workflow.c.workflow_uuid == run_id,
            subject_workflow.c.attributes["subject_type"].as_string() == subject_type,
            subject_workflow.c.attributes["subject_id"].as_string() == subject_id,
        )
        .exists()
    )


def is_started_before(run_id: sa.ColumnElement, moment: datetime) -> sa.ColumnElement[bool]:
    """Whether DBOS got the run before ``moment``. ``runs.created_at`` holds whole seconds,
    and this time holds milliseconds."""
    started = workflow_status.alias()
    return (
        sa.select(started.c.workflow_uuid)
        .where(
            started.c.workflow_uuid == run_id,
            started.c.created_at <= int(moment.timestamp() * 1000),
        )
        .exists()
    )


def is_dequeued(run_id: sa.ColumnElement) -> sa.ColumnElement:
    """Whether DBOS took the run from the queue of its subject, and the run has not
    finished, also while it is parked. Only a workflow whose runs wait in line uses that
    queue. Its dequeued run speaks for the subject over a newer run that waits."""
    dequeued = workflow_status.alias()
    return (
        sa.select(dequeued.c.workflow_uuid)
        .where(
            dequeued.c.workflow_uuid == run_id,
            dequeued.c.queue_partition_key.is_not(None),
            dequeued.c.status == "PENDING",
        )
        .exists()
    )


def latest_invocations(schedule_names: list[str], limit: int) -> sa.Select:
    """The newest invocations of each schedule, newest first. It includes manual triggers.
    The tick of a workflow on a record also gives its event ``rows``: what it did with
    each row."""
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
        sa.select(ranked, sa.cast(event_expression(ranked.c.run, "rows"), JSONB).label("rows"))
        .where(ranked.c.position <= limit)
        .order_by(ranked.c.schedule_name, ranked.c.position)
    )


def state_expression(run_id: sa.ColumnElement, input_gate: sa.ColumnElement) -> sa.ColumnElement:
    # The run's state IS the DBOS workflow's, projected onto our vocabulary; the
    # one fact DBOS can't know — parked on a gate — splits PENDING. A NULL status
    # means enqueued, not yet running: scheduled. ELSE keeps a future DBOS status
    # from crashing reads; it reads as running until mapped.
    status = workflow_status.c.status
    mapped = (
        sa.select(
            sa.case(
                (
                    status.is_(None) | status.in_(("ENQUEUED", "DELAYED")),
                    RunState.SCHEDULED.value,
                ),
                ((status == "PENDING") & input_gate.is_not(None), RunState.PARKED.value),
                (status == "PENDING", RunState.RUNNING.value),
                (status == "SUCCESS", RunState.FINISHED.value),
                (
                    status.in_(("ERROR", "MAX_RECOVERY_ATTEMPTS_EXCEEDED")),
                    RunState.FAILED.value,
                ),
                (status == "CANCELLED", RunState.CANCELLED.value),
                else_=RunState.RUNNING.value,
            )
        )
        .where(workflow_status.c.workflow_uuid == run_id)
        .correlate_except(workflow_status)
        .scalar_subquery()
    )
    # A run's row commits with or after its workflow's, so a missing workflow row
    # is deleted for good (DBOS system tables wiped): the run will never start.
    return sa.func.coalesce(mapped, RunState.ORPHANED.value)


def subject_attribute_expression(run_id: sa.ColumnElement, name: str) -> sa.ColumnElement:
    """The attribute ``name`` that Workflow.start() recorded when this run started."""
    return (
        sa.select(workflow_status.c.attributes[name].as_string())
        .where(workflow_status.c.workflow_uuid == run_id)
        .correlate_except(workflow_status)
        .scalar_subquery()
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


def retry_from_expression(run_id: sa.ColumnElement) -> sa.ColumnElement:
    """The run this one was retried from; DBOS records it when it forks."""
    return (
        sa.select(workflow_status.c.forked_from)
        .where(workflow_status.c.workflow_uuid == run_id)
        .correlate_except(workflow_status)
        .scalar_subquery()
    )


def started_by_expression(
    run_id: sa.ColumnElement, schedule_id: sa.ColumnElement
) -> sa.ColumnElement:
    """What started this run: a schedule, a watcher, a webhook or a workflow. NULL when a
    person did, and for a run that a cron's dispatch() or a row's timer started, which only
    an app has. It does not decide the logins of the browser of a run. The mark of a run
    that no person stands behind decides them. A start sets the mark when nothing names an
    account, so the run falls back to the default account. A run copies the mark of the
    run that started it, and a retry keeps it."""
    run = workflow_status.c
    # DBOS gives the run of Run now an id that starts this way.
    is_run_now = sa.func.starts_with(run_id, "sched-" + run.schedule_name + "-trigger-")
    return (
        sa.select(
            sa.case(
                # A person starts both. A retry copies the attributes of the first run.
                (run.forked_from.is_not(None) | is_run_now, None),
                (run.schedule_name.is_not(None) | schedule_id.is_not(None), "schedule"),
                else_=run.attributes["started_by"].as_string(),
            )
        )
        .where(run.workflow_uuid == run_id)
        .correlate_except(workflow_status)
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


def updated_at_expression(run_id: sa.ColumnElement) -> sa.ColumnElement:
    # DBOS stamps updated_at in epoch milliseconds; convert so it compares
    # against our timestamptz columns.
    return (
        sa.select(sa.func.to_timestamp(workflow_status.c.updated_at / 1000.0))
        .where(workflow_status.c.workflow_uuid == run_id)
        .correlate_except(workflow_status)
        .scalar_subquery()
    )
