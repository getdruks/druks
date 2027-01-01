import base64
import pickle
from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from druks.durable.constants import STEP_CHANGED_FAILURE
from druks.durable.engine import get_event
from druks.durable.models import Run
from druks.testing import seed_run
from sqlalchemy import select, text

TABLES = ("workflow_events", "workflow_events_history")


def upgrade(connection) -> None:
    migration = import_module(
        "druks.migrations.versions.5e1f0c8b7a34_what_web_reads_without_a_pickle"
    )
    with Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()


async def test_a_run_that_failed_on_a_changed_step_gets_its_kind(druks_db):
    step_changed = STEP_CHANGED_FAILURE.format(recorded="a.plan", expected="a.implement")
    for run_id, failure, kind in (
        ("changed", step_changed, None),
        ("crashed", "The page is not ready.", None),
        ("quoted", step_changed, "fatal"),
        ("silent", None, None),
    ):
        run = await seed_run(
            druks_db, kind="software_factory.build", run_id=run_id, state="failed", failure=failure
        )
        run.failure_kind = kind
    await druks_db.flush()

    await (await druks_db.connection()).run_sync(upgrade)

    kinds = await druks_db.execute(select(Run.id, Run.failure_kind).order_by(Run.id))
    assert dict(kinds.all()) == {
        "changed": "step_changed",
        "crashed": None,
        "quoted": "fatal",
        "silent": None,
    }


async def test_what_a_waiting_run_waits_on_becomes_portable_json(druks_db):
    await seed_run(druks_db, kind="software_factory.build", run_id="parked", state="running")
    await seed_run(druks_db, kind="software_factory.build", run_id="working", state="running")
    rows = (
        ("parked", "waiting_on", "review.github", "py_pickle"),
        ("working", "waiting_on", "", None),
        ("working", "other", "review.github", "py_pickle"),
    )
    for run_id, key, value, serialization in rows:
        for table in TABLES:
            columns = {"function_id": 3} if table == "workflow_events_history" else {}
            values = {
                "workflow_uuid": run_id,
                "key": key,
                "value": base64.b64encode(pickle.dumps(value)).decode(),
                "serialization": serialization,
            } | columns
            names = ", ".join(values)
            places = ", ".join(f":{name}" for name in values)
            await druks_db.execute(
                text(f"INSERT INTO dbos.{table} ({names}) VALUES ({places})"), values
            )
    connection = await druks_db.connection()
    # A second upgrade finds nothing to change.
    await connection.run_sync(upgrade)
    await connection.run_sync(upgrade)

    for table in TABLES:
        kept = await druks_db.execute(
            text(
                f"SELECT workflow_uuid, value, serialization FROM dbos.{table} "
                "WHERE key = 'waiting_on' ORDER BY workflow_uuid"
            )
        )
        assert [tuple(row) for row in kept] == [
            ("parked", '"review.github"', "portable_json"),
            ("working", '""', "portable_json"),
        ]
    assert await get_event("parked", "waiting_on") == "review.github"
