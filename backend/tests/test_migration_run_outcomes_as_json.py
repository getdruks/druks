import base64
import pickle
from datetime import UTC, datetime
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from druks.manifests.contracts import StoredFile
from druks.testing import seed_run
from sqlalchemy import text

migration = import_module("druks.migrations.versions.e3b7a1c94d52_run_outcomes_as_json")

KIND = "scan-repos"


def dump(value) -> str:
    """``value`` as DBOS keeps it."""
    return base64.b64encode(pickle.dumps(value)).decode()


async def upgrade(session, *before: str) -> None:
    """Run the migration on the schema from before it, after the statements ``before``."""

    def migrate(connection) -> None:
        for statement in (
            "ALTER TABLE durable_runs DROP COLUMN input, DROP COLUMN result, "
            "DROP COLUMN failure_kind",
            "DROP TABLE durable_step_results",
            *before,
        ):
            connection.execute(text(statement))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

    await session.flush()
    await (await session.connection()).run_sync(migrate)


async def seed_old_run(
    session, run_id, *, state="finished", name=KIND, inputs=None, output=None, in_status=False
):
    """A run as DBOS keeps it. An older DBOS kept both values in the status row."""
    await seed_run(session, kind=KIND, run_id=run_id, state=state)
    await session.execute(
        text("UPDATE dbos.workflow_status SET name = :name WHERE workflow_uuid = :id"),
        {"id": run_id, "name": name},
    )
    if in_status:
        statements = [
            "UPDATE dbos.workflow_status SET inputs = :inputs, output = :output "
            "WHERE workflow_uuid = :id"
        ]
    else:
        statements = [
            "INSERT INTO dbos.workflow_input (workflow_uuid, inputs) VALUES (:id, :inputs)",
            "INSERT INTO dbos.workflow_output (workflow_uuid, output) VALUES (:id, :output)",
        ]
    for statement in statements:
        await session.execute(text(statement), {"id": run_id, "inputs": inputs, "output": output})


async def read_outcomes(session) -> dict[str, tuple]:
    rows = await session.execute(text("SELECT id, input, result, failure_kind FROM durable_runs"))
    return {run_id: tuple(outcome) for run_id, *outcome in rows}


@pytest.mark.parametrize("is_old_dbos", [False, True], ids=["tables", "status-row"])
async def test_the_upgrade_takes_the_input_and_the_result_of_each_run_from_dbos(
    druks_db, monkeypatch, caplog, is_old_dbos
):
    # The migration reads on after it writes a batch.
    monkeypatch.setattr(migration, "_BATCH", 2)
    given = {"repo": "acme/api", "depth": 3, "__account_id__": "a"}
    results = {
        "dict": {"title": "a", "at": datetime(2026, 1, 2, tzinfo=UTC), "b": "nul \x00"},
        "model": StoredFile(id="f", name="plan.md", size=7, content_type="text/markdown"),
        "nothing": None,
        "zero": 0,
        "nan": float("nan"),
    }
    values = {
        run_id: {"inputs": dump({"args": (None, given), "kwargs": {}}), "output": dump(result)}
        for run_id, result in results.items()
    }
    # The load of this value names a class that its app no longer has.
    values["gone"] = values["zero"] | {
        "output": base64.b64encode(b"cgone_app.models\nReport\n.").decode()
    }
    for run_id, kept in values.items():
        await seed_old_run(druks_db, run_id, **kept, in_status=is_old_dbos)
    await seed_old_run(
        druks_db, "failed", state="failed", inputs=values["zero"]["inputs"], in_status=is_old_dbos
    )
    # An earlier migration gave the run another kind, and DBOS kept the old name. JSON has no
    # Infinity, so the input holds null for it, as the input of a new run does.
    await seed_old_run(
        druks_db,
        "renamed",
        name="scan.repos",
        inputs=dump({"args": (None, {"repo": "a", "depth": float("inf")}), "kwargs": {}}),
        in_status=is_old_dbos,
    )
    # The first entries took the input, the subject and the app.
    await seed_old_run(
        druks_db,
        "first",
        inputs=dump({"args": (given, {"type": "note", "id": 1}, "notes"), "kwargs": {}}),
        in_status=is_old_dbos,
    )
    # The entry of a cron takes its time and a context, which is no input.
    await seed_old_run(
        druks_db,
        "cron",
        name=f"{KIND}.scheduled",
        inputs=dump({"args": (datetime(2026, 1, 2, tzinfo=UTC), {"a": 1}), "kwargs": {}}),
        output=dump(None),
        in_status=is_old_dbos,
    )
    older = ["DROP TABLE dbos.workflow_input", "DROP TABLE dbos.workflow_output"]

    await upgrade(druks_db, *(older if is_old_dbos else []))

    outcomes = await read_outcomes(druks_db)
    assert outcomes == {
        "dict": (given, {"title": "a", "at": "2026-01-02T00:00:00Z", "b": "nul \x00"}, None),
        "model": (
            given,
            {"id": "f", "name": "plan.md", "size": 7, "content_type": "text/markdown"},
            None,
        ),
        "nothing": (given, None, None),
        "zero": (given, 0, None),
        "nan": (given, None, None),
        "gone": (given, None, None),
        "failed": (given, None, None),
        "renamed": ({"repo": "a", "depth": None}, None, None),
        "first": (None, None, None),
        "cron": (None, None, None),
    }
    assert list(outcomes["dict"][1]) == ["title", "at", "b"]
    lost = [record.args[0] for record in caplog.records if record.name == migration.logger.name]
    assert lost == [1, 2]


async def test_the_upgrade_takes_what_the_steps_of_a_manifest_file_returned(druks_db):
    await seed_old_run(druks_db, "scan", state="running")
    steps = [
        (f"{KIND}.step.scan.read", dump(None), None),
        (f"{KIND}.step.scan.write", dump({"answer": {"b": 1, "a": 2}}), None),
        (f"{KIND}.step.rate.write", dump({"answer": {"score": float("nan")}}), None),
        (f"{KIND}.step.report", None, "boom"),
        # The pages read no step with another name.
        (f"{KIND}.run.values", dump({"repo": "acme/api"}), None),
        ("run.running", dump({"kind": KIND}), None),
    ]
    await druks_db.execute(
        text(
            "INSERT INTO dbos.operation_outputs "
            "(workflow_uuid, function_id, function_name, output, error) "
            "VALUES ('scan', :number, :name, :output, :error)"
        ),
        [
            {"number": number, "name": name, "output": output, "error": error}
            for number, (name, output, error) in enumerate(steps, start=1)
        ],
    )

    await upgrade(druks_db)

    rows = await druks_db.execute(
        text("SELECT run_id, function_id, result FROM durable_step_results ORDER BY function_id")
    )
    assert rows.all() == [
        ("scan", 1, None),
        ("scan", 2, {"answer": {"b": 1, "a": 2}}),
        ("scan", 3, {"answer": {"score": None}}),
    ]


async def test_the_upgrade_of_a_fresh_install_needs_no_dbos(druks_db):
    await upgrade(druks_db, "DROP SCHEMA dbos CASCADE")

    assert await read_outcomes(druks_db) == {}
