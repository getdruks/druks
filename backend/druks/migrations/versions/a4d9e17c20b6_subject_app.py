"""Record the app that defines the subject of a run, an event and a notification."""

import contextlib
import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from druks.durable.exceptions import WorkflowError
from druks.manifests.datastructures import WatchedCard
from druks.models import Base, StoredSubject
from druks.registry import get_workflow, iter_workflows
from druks.services import Connection

revision: str = "a4d9e17c20b6"
down_revision: str | Sequence[str] | None = "e62c54b71138"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger(__name__)

_INDEX = "events_subject_idx"

# Each kind of run with each type of subject that still names no app, as the runs, the
# events and the notifications hold them. An event and a notification name their run.
_SELECT_RUN_SUBJECTS = """
    SELECT DISTINCT run.kind, status.attributes ->> 'subject_type'
    FROM dbos.workflow_status AS status
    JOIN durable_runs AS run ON run.id = status.workflow_uuid
    WHERE status.attributes ? 'subject_type' AND NOT status.attributes ? 'subject_app'
"""
_SELECT_EVENT_SUBJECTS = """
    SELECT DISTINCT run.kind, event.subject_type
    FROM events AS event
    JOIN durable_runs AS run ON run.id = event.payload ->> 'run'
    WHERE event.subject_type IS NOT NULL AND event.subject_app IS NULL
"""
_SELECT_NOTIFICATION_SUBJECTS = """
    SELECT DISTINCT run.kind, notification.subject ->> 'type'
    FROM notifications AS notification
    JOIN durable_runs AS run ON run.id = notification.run_id
    WHERE notification.subject ? 'type' AND NOT notification.subject ? 'app'
"""

_UPDATE_RUNS = """
    UPDATE dbos.workflow_status AS status
    SET attributes = status.attributes || jsonb_build_object('subject_app', CAST(:app AS text))
    FROM durable_runs AS run
    WHERE run.id = status.workflow_uuid
      AND run.kind = :kind
      AND status.attributes ->> 'subject_type' = :subject_type
      AND NOT status.attributes ? 'subject_app'
"""
_UPDATE_EVENTS = """
    UPDATE events AS event
    SET subject_app = :app
    FROM durable_runs AS run
    WHERE run.id = event.payload ->> 'run'
      AND run.kind = :kind
      AND event.subject_type = :subject_type
      AND event.subject_app IS NULL
"""
_UPDATE_NOTIFICATIONS = """
    UPDATE notifications AS notification
    SET subject = notification.subject || jsonb_build_object('app', CAST(:app AS text))
    FROM durable_runs AS run
    WHERE run.id = notification.run_id
      AND run.kind = :kind
      AND notification.subject ->> 'type' = :subject_type
      AND NOT notification.subject ? 'app'
"""
# ``announce`` on a subject records no run. It records the app that defines the subject.
_UPDATE_ANNOUNCEMENTS = """
    UPDATE events
    SET subject_app = app
    WHERE subject_type IS NOT NULL
      AND subject_app IS NULL
      AND app IS NOT NULL
      AND NOT payload ? 'run'
"""

# Every run with a subject names its app, so a read takes it with no check. A subject
# that no app defines names null.
_UPDATE_RUNS_WITHOUT_APP = """
    UPDATE dbos.workflow_status
    SET attributes = attributes || '{"subject_app": null}'
    WHERE attributes ? 'subject_type' AND NOT attributes ? 'subject_app'
"""
_COUNT_EVENTS_WITHOUT_APP = (
    "SELECT count(*) FROM events WHERE subject_type IS NOT NULL AND subject_app IS NULL"
)
_COUNT_NOTIFICATIONS_WITHOUT_APP = (
    "SELECT count(*) FROM notifications WHERE subject ? 'type' AND NOT subject ? 'app'"
)


def upgrade() -> None:
    """Add the app to the subject of an event, and give each run, event and notification
    with a subject the app that defines the subject. One that no rule finds an app for
    keeps none, so no page of a row shows it, and the log says how many there are."""
    op.add_column("events", sa.Column("subject_app", sa.String(), nullable=True))
    op.drop_index(_INDEX, table_name="events")
    op.create_index(_INDEX, "events", ["subject_app", "subject_type", "subject_id", "created_at"])

    bind = op.get_bind()
    has_dbos_tables = _has_dbos_tables(bind)
    defining_apps = _list_defining_apps(bind)
    tables = [
        (_SELECT_EVENT_SUBJECTS, _UPDATE_EVENTS),
        (_SELECT_NOTIFICATION_SUBJECTS, _UPDATE_NOTIFICATIONS),
    ]
    if has_dbos_tables:
        tables.append((_SELECT_RUN_SUBJECTS, _UPDATE_RUNS))
    for subjects, update in tables:
        for kind, subject_type in bind.execute(sa.text(subjects)).all():
            if app := _get_defining_app(kind, subject_type, defining_apps):
                bind.execute(
                    sa.text(update), {"app": app, "kind": kind, "subject_type": subject_type}
                )
    bind.execute(sa.text(_UPDATE_ANNOUNCEMENTS))
    without_app = {
        "events": bind.scalar(sa.text(_COUNT_EVENTS_WITHOUT_APP)),
        "notifications": bind.scalar(sa.text(_COUNT_NOTIFICATIONS_WITHOUT_APP)),
    }
    if has_dbos_tables:
        runs = bind.execute(sa.text(_UPDATE_RUNS_WITHOUT_APP))
        without_app["dbos.workflow_status"] = runs.rowcount
    for table, count in without_app.items():
        if count:
            logger.warning(
                "The count of rows of %s whose subject no app defines is %d. No page of a "
                "row shows them.",
                table,
                count,
            )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_dbos_tables(bind):
        op.execute(
            "UPDATE dbos.workflow_status SET attributes = attributes - 'subject_app' "
            "WHERE attributes ? 'subject_app'"
        )
    op.execute("UPDATE notifications SET subject = subject - 'app' WHERE subject ? 'app'")
    op.drop_index(_INDEX, table_name="events")
    op.create_index(_INDEX, "events", ["subject_type", "subject_id", "created_at"])
    op.drop_column("events", "subject_app")


def _has_dbos_tables(bind: sa.Connection) -> bool:
    # A fresh install migrates before DBOS creates its schema.
    return bool(bind.scalar(sa.text("SELECT to_regclass('dbos.workflow_status')")))


def _list_defining_apps(bind: sa.Connection) -> dict[str, set[str]]:
    """The apps that define a subject class of each type, among the classes that this
    process loaded and that the installation had before this upgrade. The table of a new
    record does not exist yet, because ``druks init-db`` makes the tables of the App files
    and of the apps after these migrations."""
    inspector = sa.inspect(bind)
    subject_classes = {workflow.subject for workflow in iter_workflows() if workflow.subject}
    subject_classes |= {Connection, WatchedCard}
    subject_classes |= {
        mapper.class_ for mapper in Base.registry.mappers if issubclass(mapper.class_, StoredSubject)
    }
    defining_apps = {}
    for subject_class in subject_classes:
        is_stored = issubclass(subject_class, StoredSubject)
        if is_stored and not inspector.has_table(subject_class.__tablename__):
            continue
        # A class outside every app package has no app, and no run starts on it.
        with contextlib.suppress(WorkflowError):
            defining_apps.setdefault(subject_class.subject_type, set()).add(
                subject_class.subject_app
            )
    return defining_apps


def _get_defining_app(
    kind: str, subject_type: str, defining_apps: dict[str, set[str]]
) -> str | None:
    """The app that defines the subject of the runs of ``kind`` on ``subject_type``, or
    None when no rule finds one. A run records only the app of its workflow, which can
    run on a subject of another app."""
    workflow = get_workflow(kind)
    # A watcher polls a sign-in or the card of a service, whatever its file declares now.
    watched = {Connection.subject_type, WatchedCard.subject_type}
    if workflow and workflow.watcher and subject_type in watched:
        return Connection.subject_app
    if workflow and workflow.subject and workflow.subject.subject_type == subject_type:
        # A class outside every app package has no app.
        with contextlib.suppress(WorkflowError):
            return workflow.subject.subject_app
    # The workflow is gone, or it now declares another subject.
    apps = defining_apps.get(subject_type, set())
    if len(apps) == 1:
        return next(iter(apps))
    # The kind of a workflow of an app starts with the name of the app. This keeps the
    # history of an app that is disabled.
    app, has_app, _ = kind.partition(".")
    return app if has_app else None
