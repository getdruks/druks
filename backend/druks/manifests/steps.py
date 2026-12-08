"""How a run of a workflow of a manifest file goes through its steps. The first checkpoint
of a run, ``<kind>.run.values``, reads the values that each step reads as ``workflow``,
so a replay reads the same values. A run with a repository then reads the commit that it
works at in ``<kind>.run.repository``, as ``pin_repository`` says. Each step is one
checkpoint of the run, named ``<kind>.step.<name>``, so a replay does not run a finished
step again, and a step that the run skipped stays skipped. An ``instruction`` step, and
a ``uses`` step on a Step file with a ``prompt``, is three: ``<kind>.step.<name>.read``,
the call ``<kind>.step.<name>``, and ``<kind>.step.<name>.write``. An ``ask`` step is
the one checkpoint ``<kind>.step.<name>.read``, and then the run waits on the gate
``ask``."""

import logging
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from zoneinfo import ZoneInfo

import jinja2
import pydantic
from dbos import DBOS, WorkflowSerializationFormat
from dbos import error as dbos_error
from fastapi import HTTPException
from githubkit.exception import RequestError, RequestFailed
from pydantic_core import to_json, to_jsonable_python
from sqlalchemy import delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import druks.workflows
from druks import models, registry, ui
from druks.accounts.models import Account
from druks.apps import App
from druks.core.apis.exceptions import GitHubUnavailableError, RepositoryNotFoundError
from druks.core.services import Github
from druks.durable import FatalError, Run, RunState
from druks.durable.engine import bound_session, step_session
from druks.durable.enums import ACTIVE_STATES
from druks.events.models import Event
from druks.exceptions import PermissionDenied
from druks.prompts.resolver import get_text_template
from druks.sandbox import repo as checkout
from druks.sandbox.datastructures import SandboxSecret
from druks.sandbox.exceptions import CommitNotFound
from druks.services.base import ServiceField
from druks.services.exceptions import ServiceDisabledError
from druks.workflows import AskReply, Workflow, step
from druks.workspaces import RepoWorkspace

from . import actions, loader, schemas
from .check import DROPPED_EVENTS, is_cron
from .exceptions import StepCheckError

logger = logging.getLogger(__name__)

# The command of each ``shell``. A script with no ``shell`` is bash.
COMMANDS = {"bash": "bash", "python": "python3"}
# How many characters of the end of its stderr a failed step shows.
STDERR_END = 2_000
# The types of an output whose ``value`` keeps the type of its expression, as a ``many``
# output and an output with ``fields`` do. An output of each other type is a text, and its
# ``value`` gives the text of the template.
TYPED = {"number", "boolean", "time"}
# How many runs can be above a run of a file on its chain of causes.
MAX_HOPS = 10
TIMER_WORKFLOW = "druks.manifest_timer"


class PinnedWorkspace(RepoWorkspace):
    """The checkout of the repository of a run of a file, at the commit that the run
    pinned when it started. Its box holds a token that reaches only that repository when
    the GitHub App covers it, and no GitHub token when the App does not. Git then reads a
    public repository with no token, and nobody authors its commits."""

    def __init__(self, subject) -> None:
        super().__init__(subject)
        # The run sets its pin before it asks for a box.
        self.pin = druks.workflows.current_workflow.get().pin

    @property
    def repo(self) -> str:
        return self.pin["repo"]

    @property
    def ref(self) -> None:
        return None

    @property
    def commit(self) -> str:
        return self.pin["commit"]

    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        pin = druks.workflows.current_workflow.get().pin
        if not pin["covered"]:
            return []
        return [
            SandboxSecret(
                name=cls.github.slug,
                secret_id=(await cls.github.get()).id,
                resources=(pin["repo"],),
                host=cls.github.host,
            )
        ]

    async def clone(self) -> None:
        try:
            if self.pin["covered"]:
                await super().clone()
            else:
                # A new token would come from the App, which does not cover the repository.
                await checkout.ensure(
                    self.host,
                    repo_url=f"https://github.com/{self.repo}",
                    ref=None,
                    target_path=self.repo_path,
                    commit=self.commit,
                )
        except CommitNotFound as error:
            raise FatalError(
                f"The commit {self.commit} that the run pinned is no longer in the "
                f"repository '{self.repo}', for example after a force push. Start the "
                "workflow again."
            ) from error

    async def prepare(self) -> None:
        if self.pin["covered"]:
            await super().prepare()
        else:
            await self.clone()


class NoBox:
    """The ``workspace`` of a prompt that ``try_step`` renders with no box. A read of it
    gives its own name, such as ``<workspace.repo_path>``, because only a box has it."""

    def __getattr__(self, name: str) -> str:
        # Jinja and markupsafe ask an object for dunder names such as ``__html__``.
        if name.startswith("_"):
            raise AttributeError(name)
        return f"<workspace.{name}>"

    def __str__(self) -> str:
        return "<workspace>"


def declare_steps(
    workflow: schemas.AppWorkflow | schemas.Workflow,
    *,
    records: dict[str, schemas.Record],
    workflows: list[schemas.AppWorkflow],
    instructions: dict[str, schemas.Instruction],
    step_files: dict[str, schemas.Step],
    givers: list[schemas.Entry],
) -> dict[str, Callable]:
    """The body of the ``Workflow`` class of ``workflow`` and the ``@step`` methods of
    its steps, as attributes of the class. ``workflows`` are those of the file, and a
    change of the row starts them. ``instructions`` are those of the file, by name, and
    ``step_files`` are the Step files of the installation, by name. ``givers`` give the
    type of an output with only a name.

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
    a call inside a ``@step`` does not wait for quota. It calls the instruction of a
    Step file with a ``prompt`` the same way. Each answer of a step stays in
    the run, and a later step reads it as ``workflow.<name>``. After a step that wrote
    fields of the record, or saved rows that the record lists, the body records a feed
    line with their names. After a step that its ``needs`` skipped, the body records a
    feed line with the name of the step, and the run has no answer of that step.

    A workflow with a record and a cron in ``onSchedule`` also gets the step
    ``schedule.tick`` and its ``dispatch``, as ``start_on_schedule`` and ``run_tick``
    say. A workflow with a record and a ``time`` field in ``onSchedule`` gets the step
    ``schedule.time`` instead, which its timer runs, as ``start_at_time`` says.

    The first checkpoint and each step that changed the row start each run that the
    change starts, as ``start_on_change`` says. The body then records one feed line for
    each workflow that did not start, and the run goes on.

    At an ``ask`` step, the run waits for a person, with the controls ``continue`` and
    ``stop``. The ask holds what ``get_asked`` gives for the values that the step names.
    After ``continue``, a later step reads ``workflow.answers``: one text for each
    question, in the order of the questions, and an empty text for a question with no
    answer. After ``stop``, the body records a feed line with the name of the person,
    and the run ends there. The run also ends there, and asks nobody, when each value
    that the step names is empty.

    When a workflow names the workflow in ``onWorkflowFinished``, the body ends with the
    step ``run.listeners``, as ``start_on_finish`` says, and records one feed line for
    each workflow that did not start. A run that a person stopped skips it.

    The body returns the outputs of the workflow that the run wrote."""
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
    asked = {
        workflow_step.name: [
            (name, schemas.find_asked(name, workflow, records, givers))
            for name in workflow_step.ask
        ]
        for workflow_step in workflow.steps
        if workflow_step.ask
    }

    def read_field_inputs(row: dict, given: dict) -> tuple[dict, dict]:
        """For each input named like a field of the record, with ``row``, the fields of the
        row, and ``given``, the inputs that the start gave: the value of each input that
        ``given`` leaves out, which is the field, or else its ``default`` when the field is
        empty too, and each input that ``given`` gives with another value than the field.
        A link gives the key of its row."""
        taken = {}
        changed = {}
        for entry in field_inputs:
            stored = row.get(entry.name)
            if entry.name in link_keys:
                stored = stored[link_keys[entry.name]] if stored else None
            if entry.name in given:
                # Two times with other offsets can be one time.
                if given[entry.name] != stored:
                    changed[entry.name] = given[entry.name]
            elif is_empty(stored) and "default" in entry.model_fields_set:
                taken[entry.name] = entry.default
            else:
                taken[entry.name] = to_jsonable_python(stored)
        return taken, changed

    async def read_values(self: Workflow) -> dict:
        values = self.input.model_dump(mode="json")
        given = self.input.model_dump(exclude_none=True)
        zone = ZoneInfo(self.account.local_timezone)
        fields = {}
        not_started = []
        async with step_session() as session:
            run = await session.get(Run, self.workflow_id)
            # The check refuses each circle of the files, so only a long chain, or the
            # Python code of an app, reaches the limit.
            hops = await run.get_hops()
            if hops > MAX_HOPS:
                raise FatalError(
                    f"The workflow '{self.kind}' did not start, because a chain of {hops} runs "
                    f"started it, and the limit is {MAX_HOPS}. Start the workflow by hand, or "
                    "make the chain of 'onWorkflowFinished' and 'onRecordChange' shorter."
                )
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
                    taken, fields = read_field_inputs(stored, given)
                    values |= taken
                    if fields:
                        changed = await write_fields(
                            session,
                            module,
                            workflows,
                            record,
                            records,
                            row_id=row.id,
                            fields=fields,
                            failure=f"The inputs of the workflow '{self.kind}'",
                        )
                        not_started = await start_on_change(
                            self, session, module, workflows, records, changed
                        )
        return {"values": values, "written": list(fields), "not_started": not_started}

    # The run's own repository: a field of its record, or else an input. A list of
    # repositories is data for the steps, and gives no checkout.
    repository_field = next(
        (field for field in columns if field.type == "repository" and not field.many), None
    )
    repository_input = next(
        (entry for entry in workflow.inputs if entry.type == "repository" and not entry.many),
        None,
    )

    async def pin_repository(self: Workflow, values: dict) -> dict | None:
        """The pin of the run, as ``get_pin`` gives it for the repository of the run."""
        if repository_field:
            # The row, after the first checkpoint wrote to it what the start gave.
            async with step_session() as session:
                module = sys.modules[type(self).__module__]
                row = await self.subject
                repo = (await read_record(session, module, record, records, row.id))[
                    repository_field.name
                ]
        else:
            repo = values[repository_input.name]
        return await get_pin(repo)

    # A step is the attribute ``step.<name>``, so this name is the name of no step.
    attributes = {"run.values": step(read_values)}
    # What ``try_step`` runs of each step, and the values that a run has before it, by
    # the name of the step.
    trials = {}
    known = schemas.FACTS | {entry.name for entry in workflow.inputs}
    if repository_field or repository_input:
        attributes["run.repository"] = step(pin_repository, retries=4)
    for workflow_step in workflow.steps:
        methods, shape, answer = declare_step(
            workflow_step,
            record=record,
            columns=columns,
            records=records,
            workflows=workflows,
            instruction=instructions.get(workflow_step.instruction),
            step_file=step_files.get(workflow_step.uses),
            givers=givers,
        )
        # Workflow makes each @step of the class a checkpoint named after its attribute.
        # A name with a dot is no Python name, so it never hides a method of Workflow.
        attributes |= {name: step(method) for name, method in methods.items()}
        trials[workflow_step.name] = (shape, answer, set(known))
        instruction = instructions.get(workflow_step.instruction)
        step_file = step_files.get(workflow_step.uses)
        known |= {
            output.name
            for output in [
                *workflow_step.outputs,
                *(instruction.outputs if instruction else []),
                *(step_file.outputs if step_file else []),
            ]
        }
        if workflow_step.ask:
            known.add("answers")

    def get_instruction(
        self: Workflow, workflow_step: schemas.WorkflowStep
    ) -> druks.workflows.Instruction:
        # The instruction of a Step file has the name of the file. A Workflow file has no
        # app, and its name is its kind.
        step_file = step_files.get(workflow_step.uses)
        return registry.get_instruction(
            step_file.name if step_file else f"{self.app or self.kind}.{workflow_step.instruction}"
        )

    async def run_multistep(self: Workflow, **inputs) -> dict:
        read = await getattr(self, "run.values")()
        values = read["values"]
        if read["written"]:
            await self.announce("fields.written", summary=f"inputs: {', '.join(read['written'])}")
        for line in read["not_started"]:
            await self.announce("workflow.not_started", summary=line)
        if repository_field or repository_input:
            try:
                pin = await getattr(self, "run.repository")(values)
            except dbos_error.DBOSMaxStepRetriesExceeded as error:
                # DBOS tries the read again on each failure, and keeps them. The last one
                # says why the run stops.
                raise error.errors[-1] from error
            if pin:
                # Each box of the run reads the pin, on each replay too.
                self.pin = pin
                self.workspace_class = PinnedWorkspace
        # A step answer joins ``values``, so the inputs of the run are kept before.
        held = {entry.name: values[entry.name] for entry in workflow.inputs}
        written = {}
        is_stopped = False
        for workflow_step in workflow.steps:
            attribute = f"step.{workflow_step.name}"
            step_file = step_files.get(workflow_step.uses)
            secrets = (step_file or workflow_step).secrets
            if workflow_step.ask:
                result = None
                given = await getattr(self, f"{attribute}.read")(values)
                if given:
                    questions, blocks = get_asked(
                        asked[workflow_step.name],
                        given,
                        link_names=set(link_keys),
                        records=records,
                    )
                    if not (questions or blocks):
                        break
                    request = {
                        "presentation": "in_app",
                        "label": workflow_step.name.replace("_", " ").capitalize(),
                        # Run.get_ask gives the last document of the run to an ask that names none.
                        "artifact_id": None,
                        "questions": [
                            {"id": str(position), "prompt": question, "options": []}
                            for position, question in enumerate(questions)
                        ],
                    }
                    if blocks:
                        request["context"] = blocks
                    reply = await AskReply.wait(input_request=request)
                    if reply.action == "stop":
                        person = f" by {reply.answered_by}" if reply.answered_by else ""
                        await self.announce(
                            "run.stopped", summary=f"{workflow_step.name}: stopped{person}"
                        )
                        is_stopped = True
                        break
                    # The person answers only the questions that they choose.
                    answers = [
                        reply.answers.get(str(position), "") for position in range(len(questions))
                    ]
                    result = {
                        "answer": {"answers": answers},
                        "written": [],
                        "not_started": [],
                    }
            elif workflow_step.instruction or (step_file and step_file.prompt):
                result = None
                given = await getattr(self, f"{attribute}.read")(values)
                if given:
                    agent_answer = await get_instruction(self, workflow_step)(
                        step=workflow_step.name,
                        secrets=get_box_secrets(secrets, record, given),
                        **given,
                    )
                    result = await getattr(self, f"{attribute}.write")(given, agent_answer)
            else:
                result = await getattr(self, attribute)(values)
            if result:
                values |= result["answer"]
                written |= result["answer"]
                if result["written"]:
                    await self.announce(
                        "fields.written",
                        summary=f"{workflow_step.name}: {', '.join(result['written'])}",
                    )
                for line in result["not_started"]:
                    await self.announce("workflow.not_started", summary=line)
            else:
                await self.announce("step.skipped", summary=workflow_step.name)
        outputs = {
            output.name: written[output.name]
            for output in workflow.outputs
            if output.name in written
        }
        # A person who stops the run says "do not go on", so the stop starts nothing.
        if not is_stopped and list_finish_listeners(type(self)):
            for line in await getattr(self, "run.listeners")(held | outputs):
                await self.announce("workflow.not_started", summary=line)
        return outputs

    async def try_step(self: Workflow, name: str, sample: dict) -> dict:
        """Run the step ``name`` on ``sample``, ``{"record": ..., "workflow": ...}``, as
        ``druks check manifest --step`` asks. The step reads the record from the sample,
        and the values of the run from it as a run reads them from its start and its row.
        ``started_at`` is now and ``since`` is empty, unless the sample gives them. The step
        then does what it does in a run, from the same code, and saves nothing.

        Return ``{"skipped": needs}`` when its ``needs`` skip the step, ``{"prompt": ...,
        "outputs": ...}`` for a step that an agent answers, with the prompt that the agent
        would get and the JSON schema of its answer, and ``{"answer": ...}`` for each other
        step. No agent is called. A sample with a name that the step cannot read raises
        ``StepCheckError``. The step is no ``ask`` step."""
        workflow_step = next(entry for entry in workflow.steps if entry.name == name)
        shape, answer, before = trials[name]
        if type(sample) is not dict or not all(
            type(sample.get(part, {})) is dict for part in ("record", "workflow")
        ):
            raise StepCheckError(
                'The sample is no {"record": {...}, "workflow": {...}}. Give a JSON object '
                "with these two objects, or one of them."
            )
        row = sample.get("record", {})
        given_values = sample.get("workflow", {})
        refusals = []
        if extra := sorted(set(sample) - {"record", "workflow"}):
            refusals.append(
                f"The sample has {', '.join(extra)}. A sample holds only 'record' and 'workflow'."
            )
        if "record" in sample and not record:
            refusals.append(
                f"The workflow '{self.kind}' has no record, so the sample has no 'record'."
            )
        elif record and (extra := sorted(set(row) - {field.name for field in record.fields})):
            refusals.append(
                f"The record '{workflow.record}' has no field {', '.join(extra)}. Name only "
                "fields of the record in the 'record' of the sample."
            )
        if extra := sorted(set(given_values) - before):
            refusals.append(
                f"The workflow '{self.kind}' has no input and no output before the step "
                f"'{name}' named {', '.join(extra)}. Name only these in the 'workflow' of the "
                "sample."
            )
        if refusals:
            raise StepCheckError("\n".join(refusals))
        values = {entry.name: None for entry in workflow.inputs}
        values |= {
            "started_at": datetime.now(ZoneInfo(self.account.local_timezone)).isoformat(),
            "since": None,
        }
        values |= read_field_inputs(row, given_values)[0]
        values |= given_values
        step_file = step_files.get(workflow_step.uses)
        holder = step_file or workflow_step
        if holder.run and (repository_field or repository_input):
            pin = await get_pin(
                row.get(repository_field.name)
                if repository_field
                else values[repository_input.name]
            )
            if pin:
                self.pin = pin
                self.workspace_class = PinnedWorkspace
        given = await shape(self, {"record": row if record else None, "workflow": values})
        if not given:
            return {"skipped": workflow_step.needs}
        if workflow_step.instruction or (step_file and step_file.prompt):
            instruction = get_instruction(self, workflow_step)
            context = await self.get_prompt_context(**given)
            template = await instruction.get_prompt_template(context)
            return {
                "prompt": await template.render_async(**context, workspace=NoBox()),
                "outputs": instruction.contract.model_json_schema(),
            }
        answers = {}
        for checked in await answer(self, given):
            answers |= checked.model_dump(mode="json", exclude_unset=True)
        return {"answer": answers}

    attributes["run_multistep"] = run_multistep
    attributes["try_step"] = try_step
    # The run ends its body with this step, and only a run that finishes gets there.
    # Its own work is done, so a failure that passes gets more attempts.
    attributes["run.listeners"] = step(start_on_finish, retries=4)
    if workflow.record and workflow.runs.on_schedule:
        if is_cron(workflow.runs.on_schedule):
            attributes["schedule.tick"] = step(
                lambda self: start_on_schedule(self, workflow, records)
            )
            attributes["dispatch"] = classmethod(run_tick)
        else:
            # A timer starts its run once, so a failure that passes gets more attempts.
            attributes["schedule.time"] = step(
                lambda self, row_id, time, account_id: start_at_time(
                    self, workflow, records, row_id=row_id, time=time, account_id=account_id
                ),
                retries=4,
            )
    return attributes


def declare_step(
    workflow_step: schemas.WorkflowStep,
    *,
    record: schemas.Record | None,
    columns: list[schemas.Field],
    records: dict[str, schemas.Record],
    workflows: list[schemas.AppWorkflow],
    instruction: schemas.Instruction | None,
    step_file: schemas.Step | None,
    givers: list[schemas.Entry],
) -> tuple[dict[str, Callable], Callable, Callable]:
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

    A step with ``ask`` is the one method ``step.<name>.read``. The body asks the person
    with what the method returns.

    A step with ``uses`` runs ``step_file``, its Step file, as a step with the ``run`` or
    the ``prompt``, the ``secrets`` and the outputs of that file. The Step file reads
    only its inputs: ``record`` is None, and ``workflow`` holds each input and the facts
    that Druks gives. An input takes the value of the run with its name, or else the
    field of the record. No value, an empty text and an empty list are no value: the
    input then takes its ``default``, and an input that is required fails the run. So
    does a value that does not fit its input.

    Druks checks the values and the answer against the outputs, and writes each one
    named like one of ``columns`` to that field of the row. An answer named like a
    ``many`` field of ``record`` that lists a record saves the rows of that field, as
    ``save_rows`` says. A step that ran answers its outputs as ``answer``, what the feed
    line of the step names as ``written``, and what ``start_on_change`` gives for its
    change of the row as ``not_started``.

    Beside the methods, ``declare_step`` returns the two parts of a step that
    ``try_step`` runs on a sample. ``shape(given)`` is what ``read`` does after it reads
    the row: it answers None for a step that ``needs`` skip, and what the step reads
    otherwise. ``answer(given)`` fills the outputs, runs the script of a ``run`` step,
    and returns the answers that fit the outputs, which ``write`` saves in a run."""
    templates = {}
    filled_types = {}
    printed_types = {}
    holder = step_file or workflow_step
    if step_file:
        inputs_model = loader.create_model(
            f"{workflow_step.name}_inputs",
            {
                entry.name: (
                    (loader.value_type(entry, {}), ...)
                    if entry.is_required and "default" not in entry.model_fields_set
                    else (loader.value_type(entry, {}) | None, entry.default)
                )
                for entry in step_file.inputs
            },
            loader.ManifestInput,
        )
    for output in [
        *workflow_step.outputs,
        *(instruction.outputs if instruction else []),
        *(step_file.outputs if step_file else []),
    ]:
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
    # The check lets a name with no dot name only the key of the row, typed with a service.
    sign_ins = {
        name: next(field.type for field in columns if field.name == name)
        for name in holder.secrets
        if "." not in name
    }
    lists = {
        field.name: field
        for field in (record.fields if record else [])
        if field.many and field.type in records
    }

    async def read(self: Workflow, values: dict) -> dict | None:
        given = {"record": None, "workflow": values}
        if record:
            async with step_session() as session:
                row = await self.subject
                given["record"] = await read_record(
                    session, sys.modules[type(self).__module__], record, records, row.id
                )
        return await shape(self, given)

    async def shape(self: Workflow, given: dict) -> dict | None:
        for need in workflow_step.needs:
            value = read_value(need, given, link_names)
            # The number 0 is a value, and False is not. Each run has the facts that Druks
            # gives, so a need that names one is never empty.
            if (
                need.split(".")[0] not in schemas.FACTS
                and not value
                and type(value) not in (int, float)
            ):
                return None
        if step_file:
            inputs = {
                entry.name: read_value(entry.name, given, link_names) for entry in step_file.inputs
            }
            try:
                checked = inputs_model.model_validate(
                    # False and 0 are values.
                    {name: value for name, value in inputs.items() if value not in (None, "", [])}
                )
            except pydantic.ValidationError as error:
                raise FatalError(
                    f"The step '{workflow_step.name}' of the workflow '{self.kind}' did not "
                    f"get the inputs of the Step file '{step_file.name}': "
                    f"{get_reasons(error)}. Give each of these inputs a value that fits, "
                    "in a field of the record or in an earlier step."
                ) from error
            facts = {name: given["workflow"][name] for name in schemas.FACTS}
            given = {"record": None, "workflow": facts | checked.model_dump(mode="json")}
        if sign_ins:
            # A sign-in can change while a run waits, so each step reads it again before
            # its box starts.
            app = registry.get_app(self.app)
            async with step_session():
                for name, slug in sign_ins.items():
                    handle = getattr(app, slug)
                    connection = await handle.get((given["record"] or given["workflow"])[name])
                    failure = (
                        f"The step '{workflow_step.name}' of the workflow '{self.kind}' did "
                        f"not run. The sign-in to {slug} of this row"
                    )
                    if not connection:
                        raise FatalError(
                            f"{failure} is revoked. Connect it again in Settings, then start "
                            "the workflow again."
                        )
                    if connection.account_id != self.account_id:
                        raise FatalError(
                            f"{failure} belongs to another person. Only the person who "
                            "signed in runs a workflow with their sign-in."
                        )
                    if missing := sorted(set(handle.scopes) - set(connection.scopes or [])):
                        raise FatalError(
                            f"{failure} does not grant {', '.join(missing)}. Connect it "
                            "again in Settings, then start the workflow again."
                        )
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
        listed_rows = {}
        for checked in checked_answers:
            # An optional output that the step leaves out changes no field.
            answer |= checked.model_dump(mode="json", exclude_unset=True)
            given = checked.model_dump(exclude_unset=True)
            fields |= {name: value for name, value in given.items() if name in column_names}
            for name, rows in given.items():
                # An empty list is an answer: it removes the rows of a record with no key.
                # ast-grep-ignore: rule-2
                if name in lists and rows is not None:
                    listed_rows[name] = rows
        written = list(fields)
        not_started = []
        if fields or listed_rows:
            module = sys.modules[type(self).__module__]
            # One transaction, so a row that Druks refuses leaves each field and each
            # row of the step as it was.
            async with step_session() as session:
                row = await self.subject
                changed = []
                if fields:
                    changed += await write_fields(
                        session,
                        module,
                        workflows,
                        record,
                        records,
                        row_id=row.id,
                        fields=fields,
                        failure=failure,
                    )
                for name, rows in listed_rows.items():
                    counts = await save_rows(
                        session,
                        module,
                        workflows,
                        lists[name],
                        records,
                        owner=record,
                        owner_id=row.id,
                        rows=rows,
                        failure=failure,
                    )
                    if any(counts.values()):
                        saved = ", ".join(
                            f"{count} {change}" for change, count in counts.items() if count
                        )
                        written.append(f"{name} ({saved})")
                        changed.append((record.name, row.id))
                not_started = await start_on_change(
                    self, session, module, workflows, records, changed
                )
        return {"answer": answer, "written": written, "not_started": not_started}

    async def answer(self: Workflow, given: dict) -> list[pydantic.BaseModel]:
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        checked_answers = await fill(self, given)
        if holder.run:
            command = [COMMANDS[holder.shell or "bash"], "-c", holder.run]
            completed = await self.exec(
                command,
                stdin=to_json(given).decode(),
                secrets=get_box_secrets(holder.secrets, record, given),
            )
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
        return checked_answers

    async def run_step(self: Workflow, values: dict) -> dict | None:
        given = await read(self, values)
        if not given:
            return None
        return await write(self, await answer(self, given))

    async def write_answer(self: Workflow, given: dict, agent_answer: dict) -> dict:
        # The contract of an agent has no default, so the agent answers an optional
        # output that it leaves out with a null. False, 0 and an empty list are answers.
        # ast-grep-ignore: rule-2
        answered = {name: value for name, value in agent_answer.items() if value is not None}
        given = {**given, "workflow": given["workflow"] | answered}
        return await write(self, [printed_model.model_validate(answered), *await fill(self, given)])

    if instruction or (step_file and step_file.prompt):
        methods = {
            f"step.{workflow_step.name}.read": read,
            f"step.{workflow_step.name}.write": write_answer,
        }
    elif workflow_step.ask:
        methods = {f"step.{workflow_step.name}.read": read}
    else:
        methods = {f"step.{workflow_step.name}": run_step}
    return methods, shape, answer


async def get_pin(repo: str | None) -> dict | None:
    """The repository ``repo`` and the head commit of its default branch, as GitHub
    answers them now, and whether the GitHub App covers the repository. None when there
    is no repository. A repository that GitHub does not find, or that holds no commit,
    fails the run at once: a new read would find none either."""
    if not repo:
        return None
    commit, covered = await read_head_commit(repo)
    return {"repo": repo, "commit": commit, "covered": covered}


async def check_step(
    manifests: dict[Path, schemas.Manifest], name: str, sample: dict, username: str
) -> dict:
    """Run the step ``name``, ``<workflow>.<step>``, of a workflow of ``manifests``, the
    files that ``druks check manifest --step`` checked, on ``sample`` as the person
    ``username``, and return what ``try_step`` gives. The process has loaded the
    installation with these files. ``StepCheckError`` when the files have no such step,
    when the step is an ``ask`` step, or when the install has no such person."""
    kinds = {}
    for manifest in manifests.values():
        if manifest.kind == "App":
            kinds |= {
                workflow.name: (f"{manifest.name}.{workflow.name}", workflow)
                for workflow in manifest.workflows
            }
        elif manifest.kind == "Workflow":
            kinds[manifest.name] = (manifest.name, manifest)
    names = [
        f"{workflow_name}.{workflow_step.name}"
        for workflow_name, (_, workflow) in kinds.items()
        for workflow_step in workflow.steps
    ]
    if name not in names:
        raise StepCheckError(
            f"'{name}' names no step of the files. Name one of these steps: "
            f"{', '.join(names) or 'none'}."
        )
    workflow_name, _, step_name = name.partition(".")
    kind, workflow = kinds[workflow_name]
    if next(entry for entry in workflow.steps if entry.name == step_name).ask:
        raise StepCheckError(
            f"The step '{name}' asks a person, and nobody answers it at a command line. "
            "Name a step with 'run', 'instruction' or 'uses'."
        )
    async with step_session() as session:
        account = await Account.get_for_username(session, username)
    if not account:
        raise StepCheckError(
            f"No person of the install has the username '{username}'. Give the username of "
            "a person who can run the workflow."
        )
    instance = registry.get_workflow(kind)()
    instance.account = account
    instance.account_id = account.id
    token = druks.workflows.current_workflow.set(instance)
    try:
        return await instance.try_step(step_name, sample)
    finally:
        druks.workflows.current_workflow.reset(token)


def get_box_secrets(
    names: list[str], record: schemas.Record | None, given: dict
) -> tuple[ServiceField | SandboxSecret, ...]:
    """What the box of a step gets for each name of its ``secrets``, from ``given``,
    what the step read. A name such as ``cloudflare.api_token`` is that field of the card
    of the service. A name with no dot is the key of ``record``, typed with a service:
    the box gets the sign-in that the key holds, under the slug of the service, as chat
    gives a sign-in. ``ServiceDisabledError`` when druks.toml turns the service off."""
    secrets = []
    for name in names:
        slug, _, field = name.partition(".")
        # A name with no dot is the key of the row, typed with its service.
        slug = slug if field else next(entry.type for entry in record.fields if entry.name == name)
        service = registry.service_registry.get(slug)
        if not service:
            raise ServiceDisabledError(slug)
        if field:
            secrets.append(getattr(service.fields, field))
        else:
            # A Step file reads no record, and its input of that name holds the key.
            values = given["record"] or given["workflow"]
            secrets.append(SandboxSecret(name=slug, secret_id=values[name], host=service.host))
    return tuple(secrets)


def read_value(name: str, given: dict, link_names: set[str]):
    """The value that ``name`` of a ``needs`` or an ``ask`` names in ``given``, what a
    step read. It is a value of the run, or else, when the run has none, a field of the
    record, also through one link, such as ``product.profile``."""
    path = name.split(".")
    values = given["workflow"]
    # An optional input that the start left out is None in the run, and a name can be a
    # field of the record that is no value of the run. A link input holds the key of a
    # row, so a name through a link reads the record.
    through_link = len(path) > 1 and path[0] in link_names
    # ast-grep-ignore: rule-2
    in_run = values.get(path[0]) is not None and not through_link
    value = values if in_run else given["record"]
    for part in path:
        value = value.get(part) if type(value) is dict else None
    return value


def get_asked(
    asked: list[tuple[str, schemas.Entry]],
    given: dict,
    *,
    link_names: set[str],
    records: dict[str, schemas.Record],
) -> tuple[list[str], list[ui.Block]]:
    """The questions and the context of an ``ask`` step, from ``given``, what the step
    read. ``asked`` holds each name of ``ask`` with the part that gives its type. Each
    item of a ``many`` text is one question. Each other value is one block of the
    context, by its type: a ``markdown`` is a ``ui.Markdown``, a ``text`` is a
    ``ui.Text``, and rows are a ``ui.Table`` with one column for each plain field. An
    empty value gives nothing."""
    questions = []
    blocks = []
    for name, declaration in asked:
        value = read_value(name, given, link_names)
        if not value:
            continue
        form = schemas.get_asked_form(declaration, records)
        if form == "questions":
            questions += value
        elif form == "markdown":
            blocks.append(ui.Markdown(value))
        elif form == "text":
            blocks.append(ui.Text(value))
        else:
            listed = records.get(declaration.type)
            fields = [
                field
                for field in (listed.fields if listed else declaration.fields)
                if not field.many and field.type not in records
            ]
            blocks.append(
                ui.Table(
                    columns=[ui.TableColumn(field.get_label()) for field in fields],
                    rows=[
                        ui.TableRow(
                            [
                                # False and 0 are values.
                                # ast-grep-ignore: rule-2
                                "" if row[field.name] is None else str(row[field.name])
                                for field in fields
                            ]
                        )
                        for row in value
                    ],
                )
            )
    return questions, blocks


def get_reasons(error: pydantic.ValidationError) -> str:
    """Why the answer of a step does not fit its outputs, each reason with the name of
    its output."""
    reasons = []
    for detail in error.errors():
        place = ".".join(map(str, detail["loc"]))
        reason = detail["msg"].removesuffix(".")
        reasons.append(f"{place}: {reason}" if place else reason)
    return "; ".join(reasons)


async def start_on_change(
    run: Workflow | None,
    session: AsyncSession,
    module: ModuleType,
    workflows: list[schemas.AppWorkflow],
    records: dict[str, schemas.Record],
    changed: list[tuple[str, int]],
) -> list[str]:
    """Start each run that the change of the rows ``changed`` by a step of ``run``, or
    by an event when ``run`` is None, starts, as ``actions.list_listeners`` says, with
    no input, as the account of ``run`` or the person of the event. The change starts no
    run of the workflow of ``run``, on any row. The runs enter the queue in the
    transaction of ``session``, with the write. So a step that runs again after its
    write finds no change and starts nothing, and a replay of ``run`` starts nothing.

    Give one feed line for each workflow that did not start, with its row and its
    reason: its empty needs, or why Druks refused the account."""
    starts, not_started = await actions.list_listeners(session, module, workflows, records, changed)
    app = registry.get_app_name(module.__name__)
    own = run.kind.removeprefix(f"{app}.") if run else None
    lines = [
        f"{entry['workflow']} on row {entry['row']}: empty needs {', '.join(entry['needs'])}"
        for entry in not_started
        if entry["workflow"] != own
    ]
    for entry in starts:
        if entry["workflow"] != own:
            listener = registry.get_workflow(f"{app}.{entry['workflow']}")
            row = await session.get(listener.subject, entry["row"])
            try:
                await listener.start(subject=row)
            except PermissionDenied as error:
                lines.append(f"{entry['workflow']} on row {entry['row']}: {error}")
    return lines


def list_finish_listeners(finished: type[Workflow]) -> list[type[Workflow]]:
    """The workflows of the files that name ``finished`` in ``onWorkflowFinished``. A
    workflow of an App file names a workflow of its own file before a Workflow file of
    the same name, so a finished Workflow file does not start it then."""
    name = finished.kind.removeprefix(f"{finished.app}.")
    return [
        listener
        for listener in registry.iter_workflows()
        if (manifest := vars(listener).get("manifest"))
        and name in manifest.runs.on_workflow_finished
        and (
            listener.app == finished.app
            or not (finished.app or registry.get_workflow(f"{listener.app}.{name}"))
        )
    ]


async def start_on_finish(self: Workflow, held: dict) -> list[str]:
    """Start each workflow that ``list_finish_listeners`` gives for the finished run
    ``self``, as the account of ``self``. This is the step ``run.listeners`` at the end of
    the body. It reads the needs and starts the runs in one transaction, as a change of a
    row does. So a replay after DBOS recorded the step starts nothing again. When Druks
    stops after the commit and before DBOS records the step, the step runs again, and
    each workflow gets one more run.

    A workflow with a record starts on the row of ``self``, and one with no record
    starts with no row. A row that is gone starts nothing. ``held`` holds the inputs and
    the outputs of ``self``, by name. Each input of a workflow takes the value of its
    name, when that value is not empty and the input is no field of the record of the
    workflow: the run reads such an input from the row.

    Give one feed line for each workflow that did not start on a row that is still
    there, with its reason: a value that does not fit an input, its empty needs, or why
    Druks refused the account."""
    finished = type(self)
    lines = []
    async with step_session() as session:
        row = await self.subject if finished.manifest.record else None
        for listener in list_finish_listeners(finished):
            manifest = listener.manifest
            subject = None
            fields = set()
            if manifest.record:
                if not row:
                    continue
                subject = row
                fields = {field.name for field in listener.records[manifest.record].fields}
            given = {
                entry.name: held[entry.name]
                for entry in manifest.inputs
                if entry.name in held
                and entry.name not in fields
                and not is_empty(held[entry.name])
            }
            if reason := await start_with_inputs(session, listener, given, subject):
                lines.append(f"{manifest.name}: {reason}")
    return lines


async def start_with_inputs(
    session: AsyncSession,
    listener: type[Workflow],
    given: dict,
    subject: models.StoredSubject | None,
    *,
    waits_its_turn: bool = False,
) -> str | None:
    """Start a run of the workflow ``listener`` of a file on ``subject`` with the inputs
    ``given``, when they fit its inputs and leave none of its ``needs`` empty. Return why
    it did not start: a value that does not fit an input, its empty needs, or why Druks
    refused the account. Return None when it started."""
    try:
        values = listener._run_input_model.model_validate(given)
        needs = await actions.list_empty_needs(
            session,
            sys.modules[listener.__module__],
            listener.manifest,
            listener.records,
            values,
            subject,
        )
        if needs:
            return f"empty needs {', '.join(needs)}"
        await listener.start(given, subject=subject, waits_its_turn=waits_its_turn)
    except pydantic.ValidationError as error:
        return get_reasons(error)
    except HTTPException as error:
        return error.detail
    except PermissionDenied as error:
        return str(error)


def read_event_value(published: dict, name: str, missing=None):
    """The value of ``name`` in an event: at its top, and else in its ``payload``. A
    delivery of an event that two webhooks declare can lack a name: then give
    ``missing``."""
    if name in published:
        return published[name]
    return published.get("payload", {}).get(name, missing)


def is_empty(value) -> bool:
    # False and 0 are values.
    # ast-grep-ignore: rule-2
    return value is None or value in ("", [])


async def start_on_event(name: str, /, **published) -> None:
    """Save the rows of the event ``name``, and then start each workflow of the files
    that names the event in ``onEvent``. A record or a workflow takes the event when its
    filters equal the values of ``published``. ``signals.publish`` sends the name of the
    event as the sender, so the loader connects this one function to each event that a
    workflow or the ``saves`` of a record names. blinker keeps a receiver once, so a file
    that is loaded twice still saves once and starts one run. The rows and the starts are
    in the session of the delivery, so they stay and start only when it commits. A
    workflow thus finds the row that the same event saved.

    Druks drops an event of a kind in ``DROPPED_EVENTS``: it saves no row and starts no
    workflow. Each record with ``saves``, in the order of the records of its file, saves
    one row as ``save_row`` says. A workflow with a record starts on each row whose key
    equals the value of the event with the name of the key, in the order of the ids. A
    key typed with a service takes the value ``sign_in``, which the event of a watcher on
    a sign-in gives, so such an event starts the workflow on the row of its sign-in. A
    value that does not fit the key names no row. Each run of ``onEvent`` waits its turn
    on its row, as the person of the delivery."""
    if any(read_event_value(published, field) is value for field, value in DROPPED_EVENTS.items()):
        return
    async with bound_session() as session:
        for app in registry.app_registry.all():
            if app.has_app_file:
                for record in app.manifest.records:
                    if not record.saves or name not in record.saves.on_event:
                        continue
                    filters = record.saves.on_event[name]
                    if any(
                        read_event_value(published, field) != value
                        for field, value in filters.items()
                    ):
                        continue
                    await save_row(session, app, record, name, published)
        for listener in registry.iter_workflows():
            manifest = vars(listener).get("manifest")
            if not manifest or name not in manifest.runs.on_event:
                continue
            filters = manifest.runs.on_event[name]
            if any(read_event_value(published, field) != value for field, value in filters.items()):
                continue
            rows = [None]
            if manifest.record:
                record = listener.records[manifest.record]
                key = next(field for field in record.fields if field.key)
                # Only the event of a watcher names a sign-in, so only it reaches a row
                # that holds one.
                is_sign_in = schemas.holds_a_sign_in(record, listener.records)
                value = read_event_value(published, "sign_in" if is_sign_in else key.name)
                if is_empty(value):
                    continue
                try:
                    value = pydantic.TypeAdapter(
                        loader.value_type(key, listener.records)
                    ).validate_python(value)
                except pydantic.ValidationError:
                    continue
                table = listener.subject.__table__
                rows = (
                    await session.scalars(
                        select(listener.subject)
                        .where(table.c[key.name] == value)
                        .order_by(table.c.id)
                    )
                ).all()
            for row in rows:
                await start_from_event(session, name, listener, published, row, waits_its_turn=True)


async def start_from_event(
    session: AsyncSession,
    name: str,
    listener: type[Workflow],
    published: dict,
    row: models.StoredSubject | None,
    *,
    waits_its_turn: bool = False,
) -> None:
    """Start a run of the workflow ``listener`` of a file on ``row`` for the event
    ``name``. Each input that is no field of the record takes the value of the event with
    its name, when that value is not empty. A workflow that does not start for the
    reasons of ``start_with_inputs`` gives one feed line ``workflow.not_started`` on its
    row, or one log line with no row."""
    manifest = listener.manifest
    fields = set()
    if manifest.record:
        fields = {field.name for field in listener.records[manifest.record].fields}
    given = {
        entry.name: found
        for entry in manifest.inputs
        if entry.name not in fields
        and not is_empty(found := read_event_value(published, entry.name))
    }
    reason = await start_with_inputs(session, listener, given, row, waits_its_turn=waits_its_turn)
    if reason and row:
        await Event.announce(
            session,
            row,
            "workflow.not_started",
            {"summary": f"{manifest.name} on row {row.id}: {reason}"},
        )
    elif reason:
        logger.info("The event %s did not start %s: %s", name, manifest.name, reason)


async def save_row(
    session: AsyncSession, app: type[App], record: schemas.Record, name: str, published: dict
) -> None:
    """Save one row of ``record``, a record of the App file of ``app``, from the event
    ``name`` with the values ``published``. Each field named like a field of the event
    takes its value, read as the type of the field, when the delivery has it, also when
    it is empty. A ``many`` field that lists a record takes nothing. A row with the key of
    the event takes the values that differ. Else Druks adds the row, and two deliveries
    with one new key make one row: the second one updates it.

    A new row starts each workflow that runs ``onRecordAdd`` on the record, as
    ``start_from_event`` says. A changed row starts the workflows that the change
    starts, as ``start_on_change`` says, and gives its lines to the feed of the row, or
    to the log when no workflow works on the record. An empty key, a value that does not
    fit its field, and a link that names no row save nothing and give one log line."""
    manifest = app.manifest
    records = {each.name: each for each in manifest.records}
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    table = model.__table__
    key = next(field for field in record.fields if field.key)
    saved = [
        field
        for field in record.fields
        if field.name in registry.event_fields[name] and not (field.many and field.type in records)
    ]
    # No JSON value is Ellipsis, so it marks a name that the delivery lacks.
    given = {
        field.name: found
        for field in saved
        if (found := read_event_value(published, field.name, missing=...)) is not ...
    }
    if is_empty(given.get(key.name)):
        logger.info("The event %s saved no %s: its key '%s' is empty.", name, record.name, key.name)
        return
    body_model = loader.create_model(
        f"save_{models.snake_name(record.name)}",
        {field.name: (loader.value_type(field, records) | None, None) for field in saved},
        loader.ManifestInput,
    )
    links = [field for field in record.fields if field.type in records and not field.many]
    try:
        values = body_model.model_validate(given).model_dump(exclude_unset=True)
        columns = values | await actions.get_link_columns(
            session, module, table, links, records, values
        )
    except pydantic.ValidationError as error:
        logger.info("The event %s saved no %s: %s", name, record.name, get_reasons(error))
        return
    except HTTPException as error:
        logger.info("The event %s saved no %s: %s", name, record.name, error.detail)
        return
    row_id = await session.scalar(
        pg_insert(table).values(columns).on_conflict_do_nothing().returning(table.c.id)
    )
    if row_id:
        await actions.set_timers(
            session, module, manifest.workflows, record, row_id=row_id, values=columns
        )
        listeners = [
            app.workflows.get(f"{app.name}.{workflow.name}")
            for workflow in manifest.workflows
            if workflow.record == record.name and workflow.runs.on_record_add
        ]
        if listeners:
            added = await session.get(model, row_id)
            for listener in listeners:
                await start_from_event(session, name, listener, published, added)
        return
    row_id = await session.scalar(select(table.c.id).where(table.c[key.name] == values[key.name]))
    changed = await actions.update_row(
        session, module, manifest.workflows, record, records, row_id=row_id, values=values
    )
    lines = await start_on_change(None, session, module, manifest.workflows, records, changed)
    if any(workflow.record == record.name for workflow in manifest.workflows):
        row = await session.get(model, row_id)
        for line in lines:
            await Event.announce(session, row, "workflow.not_started", {"summary": line})
    else:
        for line in lines:
            logger.info("The event %s did not start %s", name, line)


async def start_on_schedule(
    self: Workflow, workflow: schemas.AppWorkflow, records: dict[str, schemas.Record]
) -> dict:
    """Start a run of the workflow of ``self`` on each row of its record, in the order of
    the ids, with no input, as the owner of the row when the row belongs to one account,
    else as the default account. A row with an empty need gets no run. A start that Druks
    refuses for the account gets no run, and the row gets one feed line
    ``workflow.not_started`` with the reason, as a time field does.
    This is the step ``schedule.tick`` of the cron of ``workflow``.

    A row of a record with a ``repository`` field that holds a value starts only when its
    repository has a commit that no run covers. The newest run of the workflow on the row
    that did not fail covers it: a run that waits, or works with no pin yet, pins the
    newest commit when it gets there, and a run with a pin covers the head of the default
    branch when its pin names this repository at that commit.

    The tick reads the rows and the runs, then reads the heads at GitHub with no
    transaction open, then starts the runs in one transaction, as a change of a row does.
    So a tick that fails starts no run, and a replay after DBOS recorded the step starts
    no run again. When Druks stops after the commit and before DBOS records the step, the
    replay runs the step again. A row with no repository then gets one more run, which
    waits; a row with a repository finds the waiting run and gets none.

    Each row shows by its key, or by "row <id>" when it belongs to one account. Give the
    rows started, each with its run; the rows not started, each with its empty
    needs; the rows whose repository has no new commit, each with the commit that its
    newest run pinned, or None when that run has not pinned yet; and the rows whose head
    GitHub did not give, each with the reason."""
    cls = type(self)
    module = sys.modules[cls.__module__]
    table = cls.subject.__table__
    repository = next(
        (
            field.name
            for field in records[workflow.record].fields
            if field.type == "repository" and not field.many
        ),
        None,
    )
    # The Schedules page shows a tick to each person who can use the app. A row of a class
    # with an owner shows there by its id, not by its key, which is the login of its owner.
    # A SQL expression has no truth value.
    # ast-grep-ignore: rule-2
    is_owned = cls.subject.owner_id is not None

    def name(row) -> str:
        return f"row {row.id}" if is_owned else row.key

    not_started = []
    unchanged = []
    to_read = []
    ready = []
    async with step_session() as session:
        rows = (await session.scalars(select(cls.subject).order_by(cls.subject.id))).all()
        repos = {}
        if repository:
            repos = dict((await session.execute(select(table.c.id, table.c[repository]))).all())
        for row in rows:
            needs = await actions.list_empty_needs(
                session, module, workflow, records, loader.ManifestInput(), row
            )
            if needs:
                not_started.append({"id": row.id, "key": name(row), "needs": needs})
                continue
            repo = repos.get(row.id)
            if not repo:
                ready.append(row.id)
                continue
            runs = await Run.list_for_subject(session, row.subject_type, str(row.id), cls.kind)
            newest = next(
                (run for run in runs if run.state not in (RunState.FAILED, RunState.ORPHANED)),
                None,
            )
            pin = await read_pin(newest.id, cls.kind) if newest else None
            if pin:
                to_read.append((row.id, name(row), repo, pin))
            elif newest and newest.state in ACTIVE_STATES:
                unchanged.append({"id": row.id, "key": name(row), "commit": None})
            else:
                ready.append(row.id)
    unread = []
    for row_id, key, repo, pin in to_read:
        try:
            head, _ = await read_head_commit(repo)
        except (FatalError, GitHubUnavailableError) as error:
            logger.warning("The tick of %s did not read the row %s: %s", cls.kind, key, error)
            unread.append({"id": row_id, "key": key, "reason": str(error)})
            continue
        # GitHub names a repository with no case.
        if pin["repo"].lower() == repo.lower() and pin["commit"] == head:
            unchanged.append({"id": row_id, "key": key, "commit": head})
        else:
            ready.append(row_id)
    started = []
    async with step_session() as session:
        # A row removed since the first read is gone, and gets no run.
        rows = await session.scalars(
            select(cls.subject).where(cls.subject.id.in_(ready)).order_by(cls.subject.id)
        )
        for row in rows.all():
            # A row with an owner starts as its owner, and each other row as the default
            # account. One refused account does not stop the other rows.
            try:
                run_id = await cls.start(subject=row, account_id=row.owner_id)
            except PermissionDenied as error:
                await Event.announce(
                    session,
                    row,
                    "workflow.not_started",
                    {"summary": f"{workflow.name} on row {row.id}: {error}"},
                )
                continue
            started.append({"id": row.id, "key": name(row), "run": run_id})
    unchanged.sort(key=lambda entry: entry["id"])
    return {
        "started": started,
        "not_started": not_started,
        "unchanged": unchanged,
        "unread": unread,
    }


async def read_pin(run_id: str, kind: str) -> dict | None:
    """The pin of the run ``run_id`` of the workflow ``kind``: the answer of its step
    ``run.repository``. None when the run has not pinned, or has no repository."""
    # Inside a step DBOS runs this read directly and records nothing.
    steps = await DBOS.list_workflow_steps_async(run_id)
    return next(
        (
            entry["output"]
            for entry in steps
            if entry["function_name"] == f"{kind}.run.repository" and not entry["error"]
        ),
        None,
    )


async def read_head_commit(repo: str) -> tuple[str, bool]:
    """The head commit of the default branch of ``repo``, as GitHub answers it now, and
    whether the GitHub App covers the repository. A repository that GitHub does not
    find, or that holds no commit, raises ``FatalError``: a new read would find none
    either. Any other failure raises ``GitHubUnavailableError``."""
    failure = f"Druks could not read the head commit of the repository '{repo}'"
    try:
        return await Github.get_head_commit(repo)
    except RepositoryNotFoundError as error:
        raise FatalError(str(error)) from error
    except RequestFailed as error:
        status = error.response.status_code
        # GitHub's answer for a repository with no commit.
        if status == 409:
            raise FatalError(
                f"The repository '{repo}' is empty. Push a first commit to it, then start "
                "the workflow again."
            ) from error
        raise GitHubUnavailableError(
            f"{failure}: GitHub answered with the status {status}. Start the workflow again later."
        ) from error
    except RequestError as error:
        raise GitHubUnavailableError(
            f"{failure}: GitHub did not answer. Start the workflow again later."
        ) from error


async def run_tick(cls: type[Workflow]) -> None:
    """The ``dispatch`` of a workflow of a file with a record and a cron. Run its step
    ``schedule.tick``, and set its result as the event ``tick`` of the tick in portable
    JSON, which the Schedules page reads."""
    # A tick has no run, so the step runs on a bare instance, which holds nothing.
    result = await getattr(cls(), "schedule.tick")()
    await DBOS.set_event_async(
        "tick", result, serialization_type=WorkflowSerializationFormat.PORTABLE
    )


async def start_at_time(
    self: Workflow,
    workflow: schemas.AppWorkflow,
    records: dict[str, schemas.Record],
    *,
    row_id: int,
    time: datetime,
    account_id: str | None,
) -> None:
    """Start a run of the workflow of ``self`` on the row with the id ``row_id``, with no
    input, as the account ``account_id``, when the ``time`` field that ``onSchedule``
    names still holds ``time``. A removed row, and a field that holds another time or
    none, start nothing. This is the step ``schedule.time`` of the timer that
    ``actions.set_timers`` sets. It reads the row and starts the run in one
    transaction, as a tick does. When Druks stops after the commit and before DBOS
    records the step, the step runs again, and the row gets one more run, which waits,
    or one more feed line.

    A timer with no account, which ``set_held_timers`` sets, starts as the owner of the
    row when the row belongs to one account, else as the default account, as a tick does.
    A row with an empty need, and a start that Druks refuses for the account, get no
    run. The row then gets one feed line ``workflow.not_started`` with the reason."""
    cls = type(self)
    module = sys.modules[cls.__module__]
    async with step_session() as session:
        table = cls.subject.__table__
        held = await session.scalar(
            select(table.c[workflow.runs.on_schedule]).where(table.c.id == row_id)
        )
        # A removed row holds no time. Python compares two times by their instant.
        if held == time:
            row = await session.get(cls.subject, row_id)
            reason = None
            needs = await actions.list_empty_needs(
                session, module, workflow, records, loader.ManifestInput(), row
            )
            if needs:
                reason = f"empty needs {', '.join(needs)}"
            else:
                try:
                    await cls.start(subject=row, account_id=account_id or row.owner_id)
                except PermissionDenied as error:
                    reason = str(error)
            if reason:
                await Event.announce(
                    session,
                    row,
                    "workflow.not_started",
                    {"summary": f"{workflow.name} on row {row_id}: {reason}"},
                )


@DBOS.workflow(name=TIMER_WORKFLOW)
async def run_timer(kind: str, row_id: int, time: str, account_id: str | None) -> None:
    """The timer that ``actions.set_timers`` sets. Run the step ``schedule.time`` of the
    workflow ``kind``. A workflow that the files no longer hold, or that no longer runs
    on a ``time`` field, starts nothing, and the timer finishes."""
    workflow = registry.get_workflow(kind)
    if workflow and hasattr(workflow, "schedule.time"):
        # A timer has no run, so the step runs on a bare instance, which holds nothing.
        await getattr(workflow(), "schedule.time")(row_id, datetime.fromisoformat(time), account_id)


async def set_held_timers(app: type[App]) -> None:
    """The ``on_startup`` of an App file. Set the timer of each row that holds a time
    ahead in the ``time`` field that the ``onSchedule`` of a workflow names, as
    ``actions.set_timers`` does for a write. A row that has its timer keeps it, with the
    account of its write. A timer set here has no account, as the row does not record who
    wrote the time, so ``start_at_time`` starts its run as the owner of the row, else as
    the default account. So a row that held its time before the file named the field
    gets its run, and so does each row after DBOS lost its timers."""
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    records = {record.name: record for record in manifest.records}
    now = datetime.now(UTC)
    async with step_session() as session:
        for workflow in manifest.workflows:
            schedule = workflow.runs.on_schedule
            if workflow.record and schedule and not is_cron(schedule):
                table = getattr(module, workflow.record).__table__
                held = (
                    await session.execute(
                        select(table.c.id, table.c[schedule]).where(table.c[schedule] > now)
                    )
                ).all()
                for row_id, time in held:
                    await actions.set_timers(
                        session,
                        module,
                        [workflow],
                        records[workflow.record],
                        row_id=row_id,
                        values={schedule: time},
                    )
                logger.info(
                    "%s.%s: %d rows hold a time ahead in %s, and each has its timer. A timer "
                    "that Druks set at its start runs as the owner of the row, else as the "
                    "default account.",
                    app.name,
                    workflow.name,
                    len(held),
                    schedule,
                )


async def write_fields(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[schemas.AppWorkflow],
    record: schemas.Record,
    records: dict[str, schemas.Record],
    *,
    row_id: int,
    fields: dict,
    failure: str,
) -> list[tuple[str, int]]:
    """Write ``fields`` to the row of ``record`` with the id ``row_id``, and give the rows
    that the write changed, as ``actions.update_row`` does. A value that the row refuses
    fails the run, and the reason starts with ``failure``."""
    try:
        return await actions.update_row(
            session, module, workflows, record, records, row_id=row_id, values=fields
        )
    except HTTPException as error:
        raise FatalError(f"{failure} wrote no field: {error.detail}") from error
    except IntegrityError as error:
        raise FatalError(
            f"{failure} wrote no field, because the {record.name} refused the value: {error.orig}"
        ) from error


async def save_rows(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[schemas.AppWorkflow],
    field: schemas.Field,
    records: dict[str, schemas.Record],
    *,
    owner: schemas.Record,
    owner_id: int,
    rows: list[dict],
    failure: str,
) -> dict:
    """Save ``rows`` as rows that the row of ``owner`` with the id ``owner_id`` lists in
    ``field``, and give how many rows each change touched, by the name of the change.

    A row whose key the owner row lists already takes each value of the new row. A row
    with a new key is added, and each other row stays. When the listed record has no
    key, ``rows`` replace the rows of the owner row, unless they hold the same values in
    the same order. A row that lists rows itself saves them by the same rule, and a null
    there changes no row. A kept row counts as updated when one of its values differs,
    or when a row that it lists changes. A link gives the key of a row. Druks sets the
    timers of each row that it adds or updates, as ``actions.set_timers`` says. A key
    twice in ``rows``, and a row that the record refuses, fail the run, and the reason
    starts with ``failure``."""
    listed = records[field.type]
    table = getattr(module, listed.name).__table__
    owner_link = table.c[f"_{models.snake_name(owner.name)}_id"]
    key = next((each.name for each in listed.fields if each.key), None)
    links = [each for each in listed.fields if each.type in records and not each.many]
    lists = [each for each in listed.fields if each.type in records and each.many]
    counts = {"removed": 0, "added": 0, "updated": 0}
    try:
        if key:
            keys = [row[key] for row in rows]
            twice = sorted({str(each) for each in keys if keys.count(each) > 1})
            if twice:
                raise FatalError(
                    f"{failure} saved no row of '{field.name}': the key '{twice[0]}' is in "
                    "the answer more than once. Give each row a key of its own."
                )
        stored_rows = (
            (
                await session.execute(
                    select(table).where(owner_link == owner_id).order_by(table.c.id)
                )
            )
            .mappings()
            .all()
        )
        new_rows = [
            {name: value for name, value in row.items() if name in table.c}
            | await actions.get_link_columns(session, module, table, links, records, row)
            # A link to the record of the owner writes this column too, and the row
            # belongs to the row that lists it.
            | {owner_link.name: owner_id}
            for row in rows
        ]
        if key:
            by_key = {stored[key]: stored for stored in stored_rows}
            kept_rows = [by_key.get(row[key]) for row in rows]
        else:
            # An insert leaves each column that the row does not give empty.
            columns = [column.name for column in table.c if column.name != "id"]
            kept_rows = [None] * len(rows)
            if [{name: stored[name] for name in columns} for stored in stored_rows] == [
                {name: values.get(name) for name in columns} for values in new_rows
            ]:
                kept_rows = list(stored_rows)
            else:
                removed = await session.execute(delete(table).where(owner_link == owner_id))
                counts["removed"] = removed.rowcount
        for row, values, stored in zip(rows, new_rows, kept_rows, strict=True):
            is_updated = False
            if stored:
                row_id = stored["id"]
                differing = {name: value for name, value in values.items() if value != stored[name]}
                if differing:
                    is_updated = True
                    await session.execute(
                        update(table).where(table.c.id == row_id).values(differing)
                    )
                    await actions.set_timers(
                        session, module, workflows, listed, row_id=row_id, values=differing
                    )
            else:
                row_id = await session.scalar(insert(table).values(values).returning(table.c.id))
                await actions.set_timers(
                    session, module, workflows, listed, row_id=row_id, values=values
                )
                counts["added"] += 1
            for each in lists:
                # An empty list is an answer: it removes the rows of a record with no key.
                # ast-grep-ignore: rule-2
                if row[each.name] is not None:
                    saved = await save_rows(
                        session,
                        module,
                        workflows,
                        each,
                        records,
                        owner=listed,
                        owner_id=row_id,
                        rows=row[each.name],
                        failure=failure,
                    )
                    is_updated = is_updated or any(saved.values())
            if stored and is_updated:
                counts["updated"] += 1
    except HTTPException as error:
        raise FatalError(f"{failure} saved no row of '{field.name}': {error.detail}") from error
    except IntegrityError as error:
        raise FatalError(
            f"{failure} saved no row of '{field.name}', because the {listed.name} refused "
            f"the row: {error.orig}"
        ) from error
    return counts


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
