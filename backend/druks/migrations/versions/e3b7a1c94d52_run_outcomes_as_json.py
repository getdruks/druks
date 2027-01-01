"""Record what each run started with, what it returned and what kind of failure ended it, and
what each step of a workflow of a manifest file returned. Until now only DBOS kept the values,
as pickled Python objects."""

import base64
import json
import logging
import pickle
from collections.abc import Callable, Iterator
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from pydantic import JsonValue
from pydantic_core import to_jsonable_python
from sqlalchemy.dialects.postgresql import JSON

revision = "e3b7a1c94d52"
down_revision = "a92fd7c50b18"
branch_labels = None
depends_on = None

logger = logging.getLogger(__name__)

_BATCH = 500

# DBOS keeps the arguments of a workflow in workflow_input and its result in workflow_output.
# Before it had those tables, it kept both in workflow_status.
_INPUTS = """
    SELECT status.workflow_uuid AS id, {value} AS value
    FROM dbos.workflow_status AS status
    JOIN durable_runs AS run ON run.id = status.workflow_uuid
    {join}
    WHERE {value} IS NOT NULL
"""
_RESULTS = """
    SELECT status.workflow_uuid AS id, {value} AS value
    FROM dbos.workflow_status AS status
    JOIN durable_runs AS run ON run.id = status.workflow_uuid
    {join}
    WHERE status.status = 'SUCCESS' AND {value} IS NOT NULL
"""
# Each step of a manifest file has a name with this prefix, and the pages read no other step.
# So does an agent call that a Python workflow names, whose row nothing reads.
_STEP_RESULTS = """
    SELECT step.workflow_uuid AS id, step.function_id, step.output AS value
    FROM dbos.operation_outputs AS step
    JOIN durable_runs AS run ON run.id = step.workflow_uuid
    WHERE starts_with(step.function_name, run.kind || '.step.')
        AND step.error IS NULL AND step.output IS NOT NULL
"""

_UPDATE_INPUT = "UPDATE durable_runs SET input = CAST(:value AS json) WHERE id = :id"
_UPDATE_RESULT = "UPDATE durable_runs SET result = CAST(:value AS json) WHERE id = :id"
_INSERT_STEP_RESULT = """
    INSERT INTO durable_step_results (run_id, function_id, result)
    VALUES (:id, :function_id, CAST(:value AS json))
"""


def _get_source(table: str, column: str) -> dict[str, str]:
    """Where DBOS keeps ``column`` of a workflow: in ``table``, or in the status row."""
    if op.get_bind().scalar(sa.text("SELECT to_regclass(:name)"), {"name": f"dbos.{table}"}):
        return {
            "value": f"coalesce(stored.{column}, status.{column})",
            "join": f"LEFT JOIN dbos.{table} AS stored "
            "ON stored.workflow_uuid = status.workflow_uuid",
        }
    return {"value": f"status.{column}", "join": ""}


def _get_input(arguments: dict) -> JsonValue:
    """The input that a start gave a run. The entry of a workflow takes the subject, then the
    input. The entry of a cron takes its time, then a context, and that run has no input."""
    subject, given = arguments["args"]
    return None if isinstance(subject, datetime) else _dump_with_nulls(given)


def _dump_with_nulls(value: object) -> JsonValue:
    """``value`` as Druks keeps an input and the result of a step: null for NaN and Infinity.
    The result of a run can hold neither."""
    return to_jsonable_python(value, inf_nan_mode="null")


def _read_batches(select: str, get_json: Callable) -> Iterator[list[dict]]:
    """The rows of ``select`` with ``value`` as JSON text, or None where the value is None.
    ``get_json`` takes what Druks keeps from the unpickled value. A row whose value does not
    load or does not dump is left out, and the log says how many there are."""
    lost = 0
    rows = op.get_bind().execute(sa.text(select).execution_options(yield_per=_BATCH))
    for batch in rows.mappings().partitions():
        readable = []
        for row in batch:
            try:
                value = get_json(pickle.loads(base64.b64decode(row["value"])))
                text = json.dumps(value, allow_nan=False)
            # The class of an old value can be gone, and its load can then fail in any way.
            except Exception:
                lost += 1
                continue
            readable.append({**row, "value": None if text == "null" else text})
        if readable:
            yield readable
    if lost:
        logger.warning("%d values of old runs are not JSON, so the pages do not show them.", lost)


def upgrade() -> None:
    """Add the columns and the table, and fill them from what DBOS keeps of the runs. Nothing
    tells what kind of failure ended an old run, so ``failure_kind`` stays empty for it."""
    op.add_column("durable_runs", sa.Column("failure_kind", sa.String()))
    op.add_column("durable_runs", sa.Column("input", JSON(none_as_null=True)))
    op.add_column("durable_runs", sa.Column("result", JSON(none_as_null=True)))
    op.create_table(
        "durable_step_results",
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("function_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("result", JSON(none_as_null=True)),
        sa.PrimaryKeyConstraint("run_id", "function_id"),
    )
    bind = op.get_bind()
    # A fresh install migrates before DBOS creates its schema.
    if bind.scalar(sa.text("SELECT to_regclass('dbos.workflow_status')")):
        inputs = _INPUTS.format(**_get_source("workflow_input", "inputs"))
        for rows in _read_batches(inputs, _get_input):
            bind.execute(sa.text(_UPDATE_INPUT), rows)
        results = _RESULTS.format(**_get_source("workflow_output", "output"))
        for rows in _read_batches(results, to_jsonable_python):
            bind.execute(sa.text(_UPDATE_RESULT), rows)
        for rows in _read_batches(_STEP_RESULTS, _dump_with_nulls):
            bind.execute(sa.text(_INSERT_STEP_RESULT), rows)


def downgrade() -> None:
    op.drop_table("durable_step_results")
    op.drop_column("durable_runs", "result")
    op.drop_column("durable_runs", "input")
    op.drop_column("durable_runs", "failure_kind")
