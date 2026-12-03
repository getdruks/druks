"""How a run of a workflow of a manifest file goes through its steps. The first
checkpoint of a run, ``<kind>.run.values``, reads the values that each step reads as
``workflow``, so a replay reads the same values. Each step is one checkpoint of the run,
named ``<kind>.step.<name>``, so a replay does not run a finished step again, and a step
that the run skipped stays skipped. An ``instruction`` step is three:
``<kind>.step.<name>.read``, the call ``<kind>.step.<name>``, and
``<kind>.step.<name>.write``."""

import sys
from collections.abc import Callable
from types import ModuleType
from zoneinfo import ZoneInfo

import jinja2
import pydantic
from fastapi import HTTPException
from pydantic_core import to_json, to_jsonable_python
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import models
from druks.durable import FatalError, Run, RunState
from druks.durable.engine import step_session
from druks.prompts.resolver import get_text_template
from druks.registry import get_instruction
from druks.workflows import Workflow, step

from . import actions, loader, schemas

# The command of each ``shell``. A script with no ``shell`` is bash.
COMMANDS = {"bash": "bash", "python": "python3"}
# How many characters of the end of its stderr a failed step shows.
STDERR_END = 2_000
# The types of an output whose ``value`` keeps the type of its expression, as a ``many``
# output and an output with ``fields`` do. An output of each other type is a text, and its
# ``value`` gives the text of the template.
TYPED = {"number", "boolean", "time"}


def declare_steps(
    workflow: schemas.AppWorkflow | schemas.Workflow,
    *,
    records: dict[str, schemas.Record],
    instructions: dict[str, schemas.Instruction],
    givers: list[schemas.Entry],
) -> dict[str, Callable]:
    """The body of the ``Workflow`` class of ``workflow`` and the ``@step`` methods of
    its steps, as attributes of the class. ``instructions`` are those of the file, by
    name. ``givers`` give the type of an output with only a name.

    The body first reads the values of the run, in one checkpoint. They are the inputs
    of the start and the two times that Druks gives. ``started_at`` is when the run first
    started: a replay and a retry keep it. ``since`` is the ``started_at`` of the last
    run of the workflow on the row that finished, and it is empty when no run did, or
    when the workflow has no record. Both are in the time zone of the account of the
    run.

    An input named like a field of the record that the start left out takes the value
    of the field, or else its ``default`` when the field is empty too. A link gives the
    key of its row. The checkpoint writes such an input that the start gave to the
    field, when the row holds another value, and the body then records a feed line with
    the names of those fields.

    The body then goes through the steps from the top. It calls the instruction of an
    ``instruction`` step itself, between the two ``@step`` methods of that step, because
    a call inside a ``@step`` does not wait for quota. Each answer of a step stays in
    the run, and a later step reads it as ``workflow.<name>``. After a step that wrote
    fields of the record, the body records a feed line with their names. After a step
    that its ``needs`` skipped, the body records a feed line with the name of the step,
    and the run has no answer of that step. The body returns the outputs of the
    workflow that the run wrote."""
    record = records[workflow.record] if workflow.record else None
    columns = [
        field
        for field in (record.fields if record else [])
        if not (field.many and field.type in records)
    ]
    column_names = {field.name for field in columns}
    field_inputs = [entry for entry in workflow.inputs if entry.name in column_names]
    link_keys = {
        field.name: next(key.name for key in records[field.type].fields if key.key)
        for field in columns
        if field.type in records
    }

    async def read_values(self: Workflow) -> dict:
        values = self.input.model_dump(mode="json")
        given = self.input.model_dump(exclude_none=True)
        zone = ZoneInfo(self.account.local_timezone)
        fields = {}
        async with step_session() as session:
            run = await session.get(Run, self.workflow_id)
            started_at = (await run.get_first_started_at()).astimezone(zone)
            values |= {"started_at": started_at.isoformat(), "since": None}
            if record:
                row = await self.subject
                finished_run = await Run.get_latest_for_subject(
                    session,
                    subject_type=row.subject_type,
                    subject_id=str(row.id),
                    kind=self.kind,
                    state=RunState.FINISHED,
                )
                if finished_run:
                    since = (await finished_run.get_first_started_at()).astimezone(zone)
                    values["since"] = since.isoformat()
                if field_inputs:
                    module = sys.modules[type(self).__module__]
                    stored = await read_record(session, module, record, records, row.id)
                    for name, key in link_keys.items():
                        stored[name] = stored[name][key] if stored[name] else None
                    for entry in field_inputs:
                        if entry.name in given:
                            # Two times with other offsets can be one time.
                            if given[entry.name] != stored[entry.name]:
                                fields[entry.name] = given[entry.name]
                        else:
                            values[entry.name] = to_jsonable_python(stored[entry.name])
                            # False and 0 are values.
                            # ast-grep-ignore: rule-2
                            if (stored[entry.name] is None or stored[entry.name] in ("", [])) and (
                                "default" in entry.model_fields_set
                            ):
                                values[entry.name] = entry.default
                    if fields:
                        await write_fields(
                            session,
                            module,
                            record,
                            records,
                            row_id=row.id,
                            fields=fields,
                            failure=f"The inputs of the workflow '{self.kind}'",
                        )
        return {"values": values, "written": list(fields)}

    # A step is the attribute ``step.<name>``, so this name is the name of no step.
    attributes = {"run.values": step(read_values)}
    for workflow_step in workflow.steps:
        methods = declare_step(
            workflow_step,
            record=record,
            columns=columns,
            records=records,
            instruction=instructions.get(workflow_step.instruction),
            givers=givers,
        )
        # Workflow makes each @step of the class a checkpoint named after its attribute.
        # A name with a dot is no Python name, so it never hides a method of Workflow.
        attributes |= {name: step(method) for name, method in methods.items()}

    async def run_multistep(self: Workflow, **inputs) -> dict:
        read = await getattr(self, "run.values")()
        values = read["values"]
        if read["written"]:
            await self.announce("fields.written", summary=f"inputs: {', '.join(read['written'])}")
        written = {}
        for workflow_step in workflow.steps:
            attribute = f"step.{workflow_step.name}"
            failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}' did not run."
            if workflow_step.ask or workflow_step.uses:
                raise FatalError(f"{failure} Druks cannot run this kind of step yet.")
            if workflow_step.secrets:
                raise FatalError(f"{failure} Druks cannot run a step with 'secrets' yet.")
            if workflow_step.instruction:
                answer = None
                given = await getattr(self, f"{attribute}.read")(values)
                if given:
                    # A Workflow file has no app, and its name is its kind.
                    instruction = get_instruction(
                        f"{self.app or self.kind}.{workflow_step.instruction}"
                    )
                    agent_answer = await instruction(step=workflow_step.name, **given)
                    answer = await getattr(self, f"{attribute}.write")(given, agent_answer)
            else:
                answer = await getattr(self, attribute)(values)
            # A step with no outputs answers {}. Only a skipped step answers None.
            # ast-grep-ignore: rule-2
            if answer is None:
                await self.announce("step.skipped", summary=workflow_step.name)
            else:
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


def declare_step(
    workflow_step: schemas.WorkflowStep,
    *,
    record: schemas.Record | None,
    columns: list[schemas.Field],
    records: dict[str, schemas.Record],
    instruction: schemas.Instruction | None,
    givers: list[schemas.Entry],
) -> dict[str, Callable]:
    """The methods that run ``workflow_step``, by the name of their attribute. Each one
    becomes a ``@step``, so it returns plain JSON, because DBOS keeps a step result with
    pickle.

    A step first reads ``{"record": ..., "workflow": ...}``: the row of the run and the
    values of the run. It does nothing else, and answers None, when a value that
    ``needs`` names is empty: no value, an empty text, an empty list or false. A need
    names a value of the run, or else, when the run has none, a field of the record,
    also through one link, such as ``product.profile``.

    A step with ``run``, and a step with only ``value`` outputs, is the one method
    ``step.<name>``. Druks fills each output that has a ``value`` before a box starts.
    An empty value fills nothing, as an output that a script leaves out. A step with
    ``run`` then runs its script in a box of its own. The script reads what the step
    read as JSON on stdin, and prints one JSON object with the outputs that have no
    ``value``.

    A step with ``instruction``, the instruction of the file that it names, is two
    methods, and the body calls the instruction between them. ``step.<name>.read``
    returns what the step read, for the prompt. ``step.<name>.write`` takes that and the
    answer of the agent. An output that the agent answers with a null is an output that
    the step leaves out. Druks fills each ``value`` output after the answer, so its
    template reads the answer as ``workflow.<name>``.

    Druks checks the values and the answer against the outputs, and writes each one
    named like one of ``columns`` to that field of the row."""
    templates = {}
    filled_types = {}
    printed_types = {}
    for output in [*workflow_step.outputs, *(instruction.outputs if instruction else [])]:
        declaration = schemas.find_declaration(output, givers)
        python_type = loader.value_type(declaration, records)
        typed = (python_type | None, None) if output.optional else (python_type, ...)
        if output.value:
            templates[output.name] = (
                output.value,
                bool(
                    declaration.many
                    or getattr(declaration, "fields", [])
                    or declaration.type in TYPED
                ),
            )
            filled_types[output.name] = typed
        else:
            printed_types[output.name] = typed
    filled_model = loader.create_model(
        f"{workflow_step.name}_values", filled_types, loader.ManifestOutput
    )
    printed_model = loader.create_model(
        f"{workflow_step.name}_answer", printed_types, loader.ManifestOutput
    )
    column_names = {field.name for field in columns}
    link_names = {field.name for field in columns if field.type in records}

    async def read(self: Workflow, values: dict) -> dict | None:
        given = {"record": None, "workflow": values}
        if record:
            async with step_session() as session:
                row = await self.subject
                given["record"] = await read_record(
                    session, sys.modules[type(self).__module__], record, records, row.id
                )

        for need in workflow_step.needs:
            path = need.split(".")
            # An optional input that the start left out is None in the run, and a need
            # can name a field of the record that is no value of the run. A link input
            # holds the key of a row, so a need through a link reads the record.
            through_link = len(path) > 1 and path[0] in link_names
            # ast-grep-ignore: rule-2
            in_run = values.get(path[0]) is not None and not through_link
            value = values if in_run else given["record"]
            for name in path:
                value = value.get(name) if type(value) is dict else None
            # The number 0 is a value, and False is not. Each run has the facts that Druks
            # gives, so a need that names one is never empty.
            if path[0] not in schemas.FACTS and not value and type(value) not in (int, float):
                return None
        return given

    async def fill(self: Workflow, given: dict) -> list[pydantic.BaseModel]:
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        filled = {}
        for name, (text, is_typed) in templates.items():
            # The environment of the templates holds the apps of the installation, so
            # the step makes the template when it runs, after every app is loaded.
            template = get_text_template(text, is_typed=is_typed)
            try:
                value = await template.render_async(**given)
            except jinja2.TemplateError as error:
                raise FatalError(
                    f"{failure} did not fill its output '{name}': {error}. Correct the "
                    "'value' of the output."
                ) from error
            if not (jinja2.is_undefined(value) or value in (None, "")):
                filled[name] = value
        try:
            return [filled_model.model_validate(filled)] if templates else []
        except pydantic.ValidationError as error:
            raise FatalError(
                f"{failure} filled a value that does not fit its output: "
                f"{get_reasons(error)}. Correct the 'value' of the output, or its type."
            ) from error

    async def write(self: Workflow, checked_answers: list[pydantic.BaseModel]) -> dict:
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        answer = {}
        fields = {}
        for checked in checked_answers:
            # An optional output that the step leaves out changes no field.
            answer |= checked.model_dump(mode="json", exclude_unset=True)
            fields |= {
                name: value
                for name, value in checked.model_dump(exclude_unset=True).items()
                if name in column_names
            }
        if fields:
            async with step_session() as session:
                row = await self.subject
                await write_fields(
                    session,
                    sys.modules[type(self).__module__],
                    record,
                    records,
                    row_id=row.id,
                    fields=fields,
                    failure=failure,
                )
        return answer

    async def run_step(self: Workflow, values: dict) -> dict | None:
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        given = await read(self, values)
        if not given:
            return None
        checked_answers = await fill(self, given)
        if workflow_step.run:
            command = [COMMANDS[workflow_step.shell or "bash"], "-c", workflow_step.run]
            completed = await self.exec(command, stdin=to_json(given).decode())
            stderr = completed.stderr[-STDERR_END:]
            stderr_end = f" The end of its stderr:\n{stderr}" if stderr else ""
            if completed.returncode:
                raise FatalError(
                    f"{failure} exited with the code {completed.returncode}.{stderr_end}"
                )
            if printed_types:
                try:
                    checked_answers.append(printed_model.model_validate_json(completed.stdout))
                except pydantic.ValidationError as error:
                    raise FatalError(
                        f"{failure} printed an answer that does not fit its outputs: "
                        f"{get_reasons(error)}. Print one JSON object with the outputs of the "
                        f"step, and write each other line to stderr.{stderr_end}"
                    ) from error
        return await write(self, checked_answers)

    async def write_answer(self: Workflow, given: dict, agent_answer: dict) -> dict:
        # The contract of an agent has no default, so the agent answers an optional
        # output that it leaves out with a null. False, 0 and an empty list are answers.
        # ast-grep-ignore: rule-2
        answered = {name: value for name, value in agent_answer.items() if value is not None}
        given = {**given, "workflow": given["workflow"] | answered}
        return await write(self, [printed_model.model_validate(answered), *await fill(self, given)])

    if instruction:
        return {
            f"step.{workflow_step.name}.read": read,
            f"step.{workflow_step.name}.write": write_answer,
        }
    return {f"step.{workflow_step.name}": run_step}


def get_reasons(error: pydantic.ValidationError) -> str:
    """Why the answer of a step does not fit its outputs, each reason with the name of
    its output."""
    reasons = []
    for detail in error.errors():
        place = ".".join(map(str, detail["loc"]))
        reason = detail["msg"].removesuffix(".")
        reasons.append(f"{place}: {reason}" if place else reason)
    return "; ".join(reasons)


async def write_fields(
    session: AsyncSession,
    module: ModuleType,
    record: schemas.Record,
    records: dict[str, schemas.Record],
    *,
    row_id: int,
    fields: dict,
    failure: str,
) -> None:
    """Write ``fields`` to the row of ``record`` with the id ``row_id``. A link gives the
    key of a row. A value that the row refuses fails the run, and the reason starts
    with ``failure``."""
    table = getattr(module, record.name).__table__
    links = [field for field in record.fields if field.type in records and not field.many]
    try:
        link_columns = await actions.get_link_columns(
            session, module, table, links, records, fields
        )
        await session.execute(
            update(table).where(table.c.id == row_id).values(fields | link_columns)
        )
    except HTTPException as error:
        raise FatalError(f"{failure} wrote no field: {error.detail}") from error
    except IntegrityError as error:
        raise FatalError(
            f"{failure} wrote no field, because the {record.name} refused the value: {error.orig}"
        ) from error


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
