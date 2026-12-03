"""How a run of a workflow of a manifest file goes through its steps. Each step is one
checkpoint of the run, named ``<kind>.step.<name>``, so a replay does not run a finished
step again."""

import sys
from collections.abc import Callable
from types import ModuleType

import pydantic
from fastapi import HTTPException
from pydantic_core import to_json
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import models
from druks.durable import FatalError
from druks.durable.engine import step_session
from druks.workflows import Workflow, step

from . import actions, loader, schemas

# The command of each ``shell``. A script with no ``shell`` is bash.
COMMANDS = {"bash": "bash", "python": "python3"}
# How many characters of the end of its stderr a failed step shows.
STDERR_END = 2_000


def declare_steps(
    workflow: schemas.AppWorkflow | schemas.Workflow,
    *,
    records: dict[str, schemas.Record],
    givers: list[schemas.Entry],
) -> dict[str, Callable]:
    """The body of the ``Workflow`` class of ``workflow`` and one ``@step`` for each of
    its ``run`` steps, as attributes of the class. ``givers`` give the type of an output
    with only a name.

    The body goes through the steps from the top. Each answer of a step stays in the
    run, and a later step reads it as ``workflow.<name>``. After a step that wrote
    fields of the record, the body records a feed line with their names. The body
    returns the outputs of the workflow that the run wrote."""
    record = records[workflow.record] if workflow.record else None
    columns = [
        field
        for field in (record.fields if record else [])
        if not (field.many and field.type in records)
    ]
    column_names = {field.name for field in columns}
    attributes = {}
    for workflow_step in workflow.steps:
        if workflow_step.run:
            # Workflow makes each @step of the class a checkpoint named after its attribute.
            # A name with a dot is no Python name, so it never hides a method of Workflow.
            attributes[f"step.{workflow_step.name}"] = step(
                declare_run_step(
                    workflow_step,
                    record=record,
                    columns=columns,
                    records=records,
                    givers=givers,
                )
            )

    async def run_multistep(self: Workflow, **inputs) -> dict:
        values = self.input.model_dump(mode="json")
        written = {}
        for workflow_step in workflow.steps:
            failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}' did not run."
            if not workflow_step.run:
                raise FatalError(f"{failure} Druks cannot run this kind of step yet.")
            if (
                workflow_step.secrets
                or workflow_step.needs
                or any(output.value for output in workflow_step.outputs)
            ):
                raise FatalError(
                    f"{failure} Druks cannot run a step with 'secrets', 'needs' or an output "
                    "with a 'value' yet."
                )
            answer = await getattr(self, f"step.{workflow_step.name}")(values)
            values |= answer
            written |= answer
            fields = [name for name in answer if name in column_names]
            if fields:
                await self.announce(
                    "fields.written", summary=f"{workflow_step.name}: {', '.join(fields)}"
                )
        return {
            output.name: written[output.name]
            for output in workflow.outputs
            if output.name in written
        }

    attributes["run_multistep"] = run_multistep
    return attributes


def declare_run_step(
    workflow_step: schemas.WorkflowStep,
    *,
    record: schemas.Record | None,
    columns: list[schemas.Field],
    records: dict[str, schemas.Record],
    givers: list[schemas.Entry],
) -> Callable:
    """The method that runs the script of ``workflow_step`` in a box of its own. The
    script reads ``{"record": ..., "workflow": ...}`` as JSON on stdin and prints one
    JSON object with the outputs of the step. Druks checks the answer and writes each
    answer named like one of ``columns`` to that field of the row. The method returns the
    answer as plain JSON, because DBOS keeps a step result with pickle."""
    answers = {}
    for output in workflow_step.outputs:
        if output.value:
            continue
        python_type = loader.value_type(schemas.find_declaration(output, givers), records)
        answers[output.name] = (python_type | None, None) if output.optional else (python_type, ...)
    answer_model = loader.create_model(
        f"{workflow_step.name}_answer", answers, loader.ManifestOutput
    )
    column_names = {field.name for field in columns}
    links = [field for field in columns if field.type in records]
    command = [COMMANDS[workflow_step.shell or "bash"], "-c", workflow_step.run]

    async def run_step(self: Workflow, values: dict) -> dict:
        module = sys.modules[type(self).__module__]
        given = {"record": None, "workflow": values}
        if record:
            async with step_session() as session:
                row = await self.subject
                given["record"] = await read_record(session, module, record, records, row.id)
        completed = await self.exec(command, stdin=to_json(given).decode())
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        stderr = completed.stderr[-STDERR_END:]
        stderr_end = f" The end of its stderr:\n{stderr}" if stderr else ""
        if completed.returncode:
            raise FatalError(f"{failure} exited with the code {completed.returncode}.{stderr_end}")
        answer = {}
        if answers:
            try:
                checked = answer_model.model_validate_json(completed.stdout)
            except pydantic.ValidationError as error:
                reasons = []
                for detail in error.errors():
                    place = ".".join(map(str, detail["loc"]))
                    reason = detail["msg"].removesuffix(".")
                    reasons.append(f"{place}: {reason}" if place else reason)
                raise FatalError(
                    f"{failure} printed an answer that does not fit its outputs: "
                    f"{'; '.join(reasons)}. Print one JSON object with the outputs of the "
                    f"step, and write each other line to stderr.{stderr_end}"
                ) from error
            # An optional output that the script leaves out changes no field.
            fields = {
                name: value
                for name, value in checked.model_dump(exclude_unset=True).items()
                if name in column_names
            }
            if fields:
                table = getattr(module, record.name).__table__
                async with step_session() as session:
                    try:
                        fields |= await actions.get_link_columns(
                            session, module, table, links, records, fields
                        )
                        await session.execute(
                            update(table).where(table.c.id == row.id).values(fields)
                        )
                    except HTTPException as error:
                        raise FatalError(f"{failure} wrote no field: {error.detail}") from error
                    except IntegrityError as error:
                        raise FatalError(
                            f"{failure} wrote no field, because the {record.name} refused "
                            f"the answer: {error.orig}"
                        ) from error
            answer = checked.model_dump(mode="json", exclude_unset=True)
        return answer

    return run_step


async def read_record(
    session: AsyncSession,
    module: ModuleType,
    record: schemas.Record,
    records: dict[str, schemas.Record],
    row_id: int,
) -> dict:
    """The fields of the row of ``record`` with the id ``row_id``, by name. A link holds
    the fields of the linked row, and a ``many`` field that lists a record holds its
    rows. A link inside a linked or listed row holds the id of its row."""
    table = getattr(module, record.name).__table__
    row = (await session.execute(select(table).where(table.c.id == row_id))).mappings().one()
    values = get_fields(record, row)
    for field in record.fields:
        if field.type in records:
            linked = getattr(module, field.type).__table__
            if field.many:
                owner_link = linked.c[f"_{models.snake_name(record.name)}_id"]
                rows = await session.execute(
                    select(linked).where(owner_link == row_id).order_by(linked.c.id)
                )
                values[field.name] = [
                    get_fields(records[field.type], listed) for listed in rows.mappings()
                ]
            elif values[field.name]:
                linked_row = await session.execute(
                    select(linked).where(linked.c.id == values[field.name])
                )
                values[field.name] = get_fields(records[field.type], linked_row.mappings().one())
    return values


def get_fields(record: schemas.Record, row) -> dict:
    """The fields of ``record`` that are columns of ``row``, by name."""
    return {field.name: row[field.name] for field in record.fields if field.name in row}
