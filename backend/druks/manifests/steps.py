"""How a run of a workflow of a manifest file goes through its steps. The first checkpoint
of a run, ``<kind>.run.values``, reads the values that each step reads as ``workflow``,
so a replay reads the same values. A run with a repository then reads the commit that it
works at in ``<kind>.run.repository``, as ``pin_repository`` says. A step is two
checkpoints of the run: ``<kind>.step.<name>``, which fills its values and runs its
script, and ``<kind>.step.<name>.write``, which saves the answer. So a replay does not
run a finished step again, a write that runs again saves the answer that the script
gave, and a step that the run skipped stays skipped. An ``instruction`` step, and a
``uses`` step on a Step file with a ``prompt``, is three: ``<kind>.step.<name>.read``,
the call ``<kind>.step.<name>``, and ``<kind>.step.<name>.write``. An ``ask`` step is
the one checkpoint ``<kind>.step.<name>.read``, and then the run waits on the gate
``ask``. A ``uses`` step on a Workflow file is two: ``<kind>.step.<name>.read``, which
lists the start of the workflow of that file, and ``<kind>.step.<name>.write``, which
saves its outputs. Between them the body starts that workflow and waits for it.

No checkpoint starts a run. A checkpoint lists what its work starts, as
``get_listed_start`` says, and the body starts it, as ``start_listed`` says."""

import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from zoneinfo import ZoneInfo

import jinja2
import pydantic
from dbos import DBOS, StepOptions, WorkflowSerializationFormat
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

from . import actions, python_types, schemas
from .check import DROPPED_EVENTS, is_cron
from .exceptions import NotStarted, StepCheckError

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
        return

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
    workflow_files: dict[str, schemas.Workflow],
    givers: list[schemas.Entry],
) -> dict[str, Callable]:
    """The body of the ``Workflow`` class of ``workflow`` and the ``@step`` methods of
    its steps, as attributes of the class. ``workflows`` are those of the file, and a
    change of the row starts them. ``instructions`` are those of the file, by name.
    ``step_files`` and ``workflow_files`` are the Step files and the Workflow files of
    the installation, by name. ``givers`` give the type of an output with only a name.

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
    ``schedule.tick`` and its ``dispatch``, as ``list_tick_starts`` and ``run_tick``
    say. A workflow with a record and a ``time`` field in ``onSchedule`` gets the step
    ``schedule.time`` instead, which its timer runs, as ``list_timer_starts`` says.

    The first checkpoint and each step that changed the row list each run that the
    change starts, as ``list_change_starts`` says. The body then starts each one, as
    ``start_listed`` says, and records one feed line for each workflow that did not
    start, and the run goes on.

    At an ``ask`` step, the run waits for a person, with the controls ``continue`` and
    ``stop``. The ask holds what ``get_asked`` gives for the values that the step names.
    After ``continue``, a later step reads ``workflow.answers``: one text for each
    question, in the order of the questions, and an empty text for a question with no
    answer. After ``stop``, the body records a feed line with the name of the person,
    and the run ends there. The run also ends there, and asks nobody, when each value
    that the step names is empty.

    When a workflow names the workflow in ``onWorkflowFinished``, the body ends with the
    step ``run.listeners``, as ``list_finish_starts`` says. The body then starts each run
    that the step lists, and records one feed line for each workflow that did not start.
    A run that a person stopped skips both.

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
        starts = []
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
                        starts = await list_change_starts(
                            session, module, workflows, records, changed, own=self.kind
                        )
        return {"values": values, "written": list(fields), "starts": starts}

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
    # What the body runs of each step that asks nobody, by the name of the step.
    runs = {}
    # What ``try_step`` runs of each step, the part that holds its script, and the values
    # that a run has before it, by the name of the step.
    trials = {}
    known = schemas.FACTS | {entry.name for entry in workflow.inputs}
    if repository_field or repository_input:
        attributes["run.repository"] = step(pin_repository, retries=4)
    for workflow_step in workflow.steps:
        instruction = instructions.get(workflow_step.instruction)
        # The one read of ``uses``: each other place takes the Step file or the Workflow
        # file from here.
        step_file = step_files.get(workflow_step.uses)
        workflow_file = workflow_files.get(workflow_step.uses)
        holder = step_file or workflow_step
        outputs = [
            *workflow_step.outputs,
            *(instruction.outputs if instruction else []),
            *(step_file.outputs if step_file else []),
            *(workflow_file.outputs if workflow_file else []),
        ]
        methods, runs[workflow_step.name], shape, try_answer = declare_step(
            workflow_step,
            record=record,
            columns=columns,
            records=records,
            workflows=workflows,
            instruction=instruction,
            step_file=step_file,
            workflow_file=workflow_file,
            holder=holder,
            outputs=outputs,
            givers=givers,
        )
        # Workflow makes each @step of the class a checkpoint named after its attribute.
        # A name with a dot is no Python name, so it never hides a method of Workflow.
        attributes |= {name: step(method) for name, method in methods.items()}
        trials[workflow_step.name] = (shape, try_answer, holder, set(known))
        known |= {output.name for output in outputs}
        if workflow_step.ask:
            known.add("answers")

    async def run_multistep(self: Workflow, **inputs) -> dict:
        read = await getattr(self, "run.values")()
        values = read["values"]
        if read["written"]:
            await self.announce("fields.written", summary=f"inputs: {', '.join(read['written'])}")
        await start_from_run(self, read["starts"])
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
            if workflow_step.ask:
                result = None
                given = await getattr(self, f"step.{workflow_step.name}.read")(values)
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
                    result = {"answer": {"answers": answers}, "written": [], "starts": []}
            else:
                result = await runs[workflow_step.name](self, values)
            if result:
                values |= result["answer"]
                written |= result["answer"]
                if result["written"]:
                    await self.announce(
                        "fields.written",
                        summary=f"{workflow_step.name}: {', '.join(result['written'])}",
                    )
                await start_from_run(self, result["starts"])
            else:
                await self.announce("step.skipped", summary=workflow_step.name)
        outputs = {
            output.name: written[output.name]
            for output in workflow.outputs
            if output.name in written
        }
        # A person who stops the run says "do not go on", so the stop starts nothing.
        if not is_stopped and list_finish_listeners(type(self)):
            await start_from_run(self, await getattr(self, "run.listeners")(held | outputs))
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
        shape, try_answer, holder, before = trials[name]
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
        return await try_answer(self, given)

    attributes["run_multistep"] = run_multistep
    attributes["try_step"] = try_step
    # The run ends its body after this step, and only a run that finishes gets there.
    # Its own work is done, so a failure that passes gets more attempts.
    attributes["run.listeners"] = step(list_finish_starts, retries=4)
    if workflow.record and workflow.runs.on_schedule:
        if is_cron(workflow.runs.on_schedule):
            attributes["schedule.tick"] = step(
                lambda self: list_tick_starts(self, workflow, records)
            )
            attributes["dispatch"] = classmethod(run_tick)
        else:
            # A timer starts its run once, so a failure that passes gets more attempts.
            attributes["schedule.time"] = step(
                lambda self, row_id, time, account_id: list_timer_starts(
                    self, workflow, row_id=row_id, time=time, account_id=account_id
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
    workflow_file: schemas.Workflow | None,
    holder: schemas.Step | schemas.WorkflowStep,
    outputs: list[schemas.Output],
    givers: list[schemas.Entry],
) -> tuple[dict[str, Callable], Callable | None, Callable, Callable | None]:
    """The methods that run ``workflow_step``, by the name of their attribute. Each one
    becomes a ``@step``, so it returns plain JSON, because DBOS keeps a step result with
    pickle. ``holder`` is the part that holds the ``run``, the ``prompt`` and the
    ``secrets`` of the step: ``step_file``, or else the step itself. ``outputs`` are the
    outputs of the step, of its instruction and of its Step file or its Workflow file.

    A step first reads ``{"record": ..., "workflow": ...}``: the row of the run and the
    values of the run. It does nothing else, and answers None, when a value that
    ``needs`` names is empty, as ``actions.is_empty_need`` says. A need names a value of
    the run, or else, when the run has none, a field of the record, also through one
    link, such as ``product.profile``.

    A step with ``run``, and a step with only ``value`` outputs, is two methods.
    ``step.<name>`` fills each output that has a ``value`` before a box starts. An empty
    value fills nothing, as an output that a script leaves out. A step with ``run`` then
    runs its script in a box of its own. The script reads what the step read as JSON on
    stdin, and prints one JSON object with the outputs that have no ``value``.
    ``step.<name>.write`` takes the answers and saves them. So a write that runs again
    saves the answer that the script gave, and runs no script.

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

    A step with ``uses`` can also name ``workflow_file``, a Workflow file. It is two
    methods, and the body starts the workflow of the file between them, as a run of its
    own for the account of the caller, and waits for it. ``step.<name>.read`` shapes the
    inputs of the file as those of a Step file, and returns the start, as
    ``get_listed_start`` gives it, after ``check_listed``. ``step.<name>.write`` takes
    the outputs that the run of the file returned. The step fails the run when the
    workflow of the file does not start, fails or is stopped.

    Druks checks the values and the answer against the outputs, and writes each one
    named like one of ``columns`` to that field of the row. An answer named like a
    ``many`` field of ``record`` that lists a record saves the rows of that field, as
    ``save_rows`` says. A step that ran answers its outputs as ``answer``, what the feed
    line of the step names as ``written``, and what ``list_change_starts`` gives for its
    change of the row as ``starts``.

    Beside the methods, ``declare_step`` returns three functions. ``run(values)`` is
    what the body does for the step: it calls the methods, and the instruction between
    them, and answers what ``write`` answers, or None for a step that ``needs`` skip.
    ``shape(given)`` is what ``read`` does after it reads the row: it answers None for a
    step that ``needs`` skip, and what the step reads otherwise. ``try_answer(given)`` is
    what ``try_step`` gives for a step that ``shape`` did not skip. An ``ask`` step has
    no ``run`` and no ``try_answer``: the body asks the person itself."""
    attribute = f"step.{workflow_step.name}"
    templates = {}
    filled_types = {}
    printed_types = {}
    # The file that ``uses`` names. The step gives it its inputs.
    used = step_file or workflow_file
    if used:
        inputs_model = python_types.create_model(
            f"{workflow_step.name}_inputs",
            {
                entry.name: (
                    (python_types.value_type(entry, {}), ...)
                    if entry.is_required and "default" not in entry.model_fields_set
                    else (python_types.value_type(entry, {}) | None, entry.default)
                )
                for entry in used.inputs
            },
            python_types.ManifestInput,
        )
    for output in outputs:
        declaration = schemas.find_declaration(output, givers)
        python_type = python_types.value_type(declaration, records)
        typed = (python_type | None, None) if output.optional else (python_type, ...)
        if output.value:
            templates[output.name] = (
                output.value,
                bool(declaration.many or declaration.fields or declaration.type in TYPED),
            )
            filled_types[output.name] = typed
        else:
            printed_types[output.name] = typed
    filled_model = python_types.create_model(
        f"{workflow_step.name}_values", filled_types, python_types.ManifestOutput
    )
    printed_model = python_types.create_model(
        f"{workflow_step.name}_answer", printed_types, python_types.ManifestOutput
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
            # Each run has the facts that Druks gives, so a need that names one is never
            # empty.
            if need.split(".")[0] not in schemas.FACTS and actions.is_empty_need(
                read_value(need, given, link_names)
            ):
                return
        if used:
            inputs = {
                entry.name: read_value(entry.name, given, link_names) for entry in used.inputs
            }
            try:
                checked = inputs_model.model_validate(
                    # False and 0 are values.
                    {name: value for name, value in inputs.items() if value not in (None, "", [])}
                )
            except pydantic.ValidationError as error:
                raise FatalError(
                    f"The step '{workflow_step.name}' of the workflow '{self.kind}' did not "
                    f"get the inputs of the {used.kind} file '{used.name}': "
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
        starts = []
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
                starts = await list_change_starts(
                    session, module, workflows, records, changed, own=self.kind
                )
        return {"answer": answer, "written": written, "starts": starts}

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

    # The models of what ``answer`` gives, in its order.
    answer_models = [
        *([filled_model] if templates else []),
        *([printed_model] if holder.run and printed_types else []),
    ]

    async def answer_step(self: Workflow, values: dict) -> dict | None:
        given = await read(self, values)
        if given:
            answers = await answer(self, given)
            # A step with no output has no answer, and it still ran.
            return {
                "answers": [
                    checked.model_dump(mode="json", exclude_unset=True) for checked in answers
                ]
            }

    async def write_answers(self: Workflow, answers: list[dict]) -> dict:
        checked_answers = [
            model.model_validate(dumped)
            for model, dumped in zip(answer_models, answers, strict=True)
        ]
        return await write(self, checked_answers)

    async def write_agent_answer(self: Workflow, given: dict, agent_answer: dict) -> dict:
        # The contract of an agent has no default, so the agent answers an optional
        # output that it leaves out with a null. False, 0 and an empty list are answers.
        # ast-grep-ignore: rule-2
        answered = {name: value for name, value in agent_answer.items() if value is not None}
        given = {**given, "workflow": given["workflow"] | answered}
        return await write(self, [printed_model.model_validate(answered), *await fill(self, given)])

    def get_agent(self: Workflow) -> druks.workflows.Instruction:
        # The instruction of a Step file has the name of the file. A Workflow file has no
        # app, and its name is its kind.
        return registry.get_instruction(
            step_file.name if step_file else f"{self.app or self.kind}.{workflow_step.instruction}"
        )

    async def run_script(self: Workflow, values: dict) -> dict | None:
        ran = await getattr(self, attribute)(values)
        if ran:
            return await getattr(self, f"{attribute}.write")(ran["answers"])

    async def run_agent(self: Workflow, values: dict) -> dict | None:
        given = await getattr(self, f"{attribute}.read")(values)
        if given:
            # The body calls the agent between two steps, because a call inside a
            # ``@step`` does not wait for quota.
            agent_answer = await get_agent(self)(
                step=workflow_step.name,
                secrets=get_box_secrets(holder.secrets, record, given),
                **given,
            )
            return await getattr(self, f"{attribute}.write")(given, agent_answer)

    async def read_call(self: Workflow, values: dict) -> dict | None:
        given = await read(self, values)
        if given:
            start = get_listed_start(
                registry.get_workflow(workflow_file.name),
                None,
                inputs={
                    entry.name: given["workflow"][entry.name] for entry in workflow_file.inputs
                },
                account_id=None,
            )
            async with step_session() as session:
                return await check_listed(session, start, None)

    async def write_called_outputs(self: Workflow, called_outputs: dict) -> dict:
        try:
            checked = printed_model.model_validate(called_outputs)
        except pydantic.ValidationError as error:
            # A run returns only the outputs that its steps gave.
            raise FatalError(
                f"The step '{workflow_step.name}' of the workflow '{self.kind}' did not get "
                f"the outputs of the Workflow file '{workflow_file.name}': "
                f"{get_reasons(error)}. Make each of these outputs optional in the Workflow "
                "file, or give it a value in a step that no 'needs' skips."
            ) from error
        return await write(self, [checked])

    async def run_called(self: Workflow, values: dict) -> dict | None:
        start = await getattr(self, f"{attribute}.read")(values)
        if start:
            failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
            [started] = await start_listed([start])
            if "reason" in started:
                raise FatalError(
                    f"{failure} did not start the workflow '{workflow_file.name}': "
                    f"{started['reason']}"
                )
            called_run = f"the run {started['run']} of the workflow '{workflow_file.name}'"
            # A wait through a handle records the called run, so that a retry goes back
            # to the start of that run and starts it again.
            called = await DBOS.retrieve_workflow_async(started["run"], existing_workflow=False)
            try:
                called_outputs = await called.get_result()
            except dbos_error.DBOSUnexpectedStepError:
                # The mismatch of a replay is of this run, and the run reports it.
                raise
            except dbos_error.DBOSAwaitedWorkflowCancelledError as error:
                raise FatalError(
                    f"{failure} did not finish, because {called_run} was stopped before it "
                    "finished. Retry this workflow to start that workflow again."
                ) from error
            except Exception as error:
                # The wait raises the error of the called run, of any class.
                raise FatalError(
                    f"{failure} did not finish, because {called_run} failed: {error}"
                ) from error
            return await getattr(self, f"{attribute}.write")(called_outputs)

    async def try_called(self: Workflow, given: dict) -> dict:
        raise StepCheckError(
            f"The step '{workflow_step.name}' calls the Workflow file '{workflow_file.name}', "
            "and a check starts no workflow. Name a step of that file."
        )

    async def try_script(self: Workflow, given: dict) -> dict:
        answers = {}
        for checked in await answer(self, given):
            answers |= checked.model_dump(mode="json", exclude_unset=True)
        return {"answer": answers}

    async def try_agent(self: Workflow, given: dict) -> dict:
        agent = get_agent(self)
        context = await self.get_prompt_context(**given)
        template = await agent.get_prompt_template(context)
        return {
            "prompt": await template.render_async(**context, workspace=NoBox()),
            "outputs": agent.contract.model_json_schema(),
        }

    # The one place that tells what runs a step: a workflow of its own, an agent, a
    # person or a script. Each other kind of step is one more case here.
    if workflow_file:
        methods = {f"{attribute}.read": read_call, f"{attribute}.write": write_called_outputs}
        return methods, run_called, shape, try_called
    if instruction or (step_file and step_file.prompt):
        methods = {f"{attribute}.read": read, f"{attribute}.write": write_agent_answer}
        return methods, run_agent, shape, try_agent
    if workflow_step.ask:
        return {f"{attribute}.read": read}, None, shape, None
    methods = {attribute: answer_step, f"{attribute}.write": write_answers}
    return methods, run_script, shape, try_script


async def get_pin(repo: str | None) -> dict | None:
    """The repository ``repo`` and the head commit of its default branch, as GitHub
    answers them now, and whether the GitHub App covers the repository. None when there
    is no repository. A repository that GitHub does not find, or that holds no commit,
    fails the run at once: a new read would find none either."""
    if not repo:
        return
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


def get_listed_start(
    listener: type[Workflow],
    row: models.StoredSubject | None,
    *,
    inputs: dict,
    account_id: str | None,
    waits_its_turn: bool = False,
) -> dict:
    """One start of ``listener``, the workflow of a file, on ``row``, or on no row, as
    plain JSON: a step returns it, and ``start_listed`` starts it. It holds the id and
    the key of the row, so the start reads no row. ``account_id`` is the account of the
    run, or None for the account of the caller. With ``waits_its_turn``, the run replaces
    no run that waits on the row, and no later start replaces it. ``label`` is how a feed
    line names the start."""
    name = listener.manifest.name
    return {
        "workflow": listener.kind,
        "row": row.id if row else None,
        "key": row.key if row else None,
        "inputs": inputs,
        "account": account_id,
        "waits_its_turn": waits_its_turn,
        "label": f"{name} on row {row.id}" if row else name,
    }


async def check_listed(
    session: AsyncSession, listed: dict, row: models.StoredSubject | None
) -> dict:
    """``listed``, a start on ``row`` from ``get_listed_start``, after
    ``actions.check_start``. A start that the check refuses holds why as ``reason``,
    and ``start_listed`` does not start it."""
    listener = registry.get_workflow(listed["workflow"])
    try:
        await actions.check_start(session, listener, listed["inputs"], row)
    except NotStarted as error:
        return listed | {"reason": str(error)}
    return listed


async def start_listed(listed: list[dict]) -> list[dict]:
    """Start a run for each start of ``listed`` that holds no ``reason``. Give each start
    with the id of its run as ``run``, or with why it did not start as ``reason``: what
    it held, or why Druks refused the account.

    Call it in a workflow body, or in the session of a delivery, and never in a
    ``@step``. In a body, DBOS records each start as a child of the run, so a replay
    finds the run and starts nothing again. It reads no row, so a replay makes the same
    starts in the same order. In a delivery, the run enters the queue in the transaction
    of the delivery."""
    entries = []
    for entry in listed:
        if "reason" in entry:
            entries.append(entry)
            continue
        listener = registry.get_workflow(entry["workflow"])
        subject = None
        if entry["row"]:
            subject = {"type": listener.subject.subject_type, "id": entry["row"]}
        try:
            run_id = await listener._start(
                entry["inputs"],
                subject=subject,
                subject_key=entry["key"],
                account_id=entry["account"],
                waits_its_turn=entry["waits_its_turn"],
            )
        except PermissionDenied as error:
            entries.append(entry | {"reason": str(error)})
        else:
            entries.append(entry | {"run": run_id})
    return entries


async def start_from_run(run: Workflow, listed: list[dict]) -> None:
    """Start ``listed`` in the body of ``run``, as ``start_listed`` says, and record one
    feed line of ``run`` for each start that did not start."""
    for entry in await start_listed(listed):
        if "reason" in entry:
            await run.announce(
                "workflow.not_started", summary=f"{entry['label']}: {entry['reason']}"
            )


async def start_from_trigger(listed: list[dict], trigger: str) -> list[dict]:
    """Start ``listed`` for a tick, a timer or an event, as ``start_listed`` says, and
    give the starts that started. Each start that did not start gives one feed line
    ``workflow.not_started`` on its row, or with no row one log line that starts with
    ``trigger``, such as "The event site.pushed"."""
    entries = await start_listed(listed)
    refused = [entry for entry in entries if "reason" in entry]

    async def announce(session: AsyncSession) -> None:
        for entry in refused:
            line = f"{entry['label']}: {entry['reason']}"
            if entry["row"]:
                subject = registry.get_workflow(entry["workflow"]).subject
                # A row that is gone has no feed.
                if row := await session.get(subject, entry["row"]):
                    await Event.announce(session, row, "workflow.not_started", {"summary": line})
            else:
                logger.info("%s did not start %s", trigger, line)

    if refused:
        await run_recorded("manifest.not_started", announce)
    return [entry for entry in entries if "run" in entry]


async def run_recorded(name: str, work: Callable[[AsyncSession], Awaitable]):
    """Run ``work`` with a session and give its answer. In a workflow body it is one
    checkpoint named ``name`` with a transaction of its own: its writes commit before
    the body goes on, and a replay does not run it again. Elsewhere, in a delivery or in
    a step, it runs in the session of the caller."""

    async def checkpoint():
        async with step_session() as session:
            return await work(session)

    if DBOS.workflow_id and not DBOS.step_status:
        return await DBOS.run_step_async(StepOptions(name=name), checkpoint)
    async with bound_session() as session:
        return await work(session)


async def list_change_starts(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[schemas.AppWorkflow],
    records: dict[str, schemas.Record],
    changed: list[tuple[str, int]],
    *,
    own: str = "",
) -> list[dict]:
    """What the change of the rows ``changed`` starts, as ``actions.list_listeners``
    says, with no input, as the account of the caller: one start for each workflow, as
    ``start_listed`` takes it. A workflow with an empty need holds that as its
    ``reason``. The change by a step of a run lists no start of ``own``, the kind of
    that run, on any row.

    The step that made the change lists the starts in the transaction of its write. So
    when Druks stops after the write and before DBOS records the step, the step runs
    again, finds no change, and lists nothing: the change then starts no run."""
    starts, not_started = await actions.list_listeners(session, module, workflows, records, changed)
    app = registry.get_app_name(module.__name__)
    listed = []
    for entry in [*not_started, *starts]:
        listener = registry.get_workflow(f"{app}.{entry['workflow']}")
        if listener.kind != own:
            row = await session.get(listener.subject, entry["row"])
            start = get_listed_start(listener, row, inputs={}, account_id=None)
            if "needs" in entry:
                start["reason"] = f"empty needs {', '.join(entry['needs'])}"
            listed.append(start)
    return listed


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


async def list_finish_starts(self: Workflow, held: dict) -> list[dict]:
    """What the finished run ``self`` starts: one start, as ``start_listed`` takes it,
    for each workflow that ``list_finish_listeners`` gives, as the account of ``self``.
    This is the step ``run.listeners`` at the end of the body. It reads the needs and
    starts nothing: the body starts each run, so a replay starts none again.

    A workflow with a record starts on the row of ``self``, and one with no record
    starts with no row. A row that is gone lists nothing. ``held`` holds the inputs and
    the outputs of ``self``, by name. Each input of a workflow takes the value of its
    name, when that value is not empty and the input is no field of the record of the
    workflow: the run reads such an input from the row.

    A workflow that cannot start holds why as its ``reason``: a value that does not fit
    an input, or its empty needs."""
    finished = type(self)
    listed = []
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
            start = get_listed_start(listener, subject, inputs=given, account_id=None)
            # The feed of the run holds the line, and the run is on that row.
            start["label"] = manifest.name
            listed.append(await check_listed(session, start, subject))
    return listed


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
    that names the event in ``onEvent``, as ``take_event`` lists them.
    ``signals.publish`` sends the name of the event as the sender, so the loader connects
    this one function to each event that a workflow or the ``saves`` of a record names.
    blinker keeps a receiver once, so a file that is loaded twice still saves once and
    starts one run.

    Druks drops an event of a kind in ``DROPPED_EVENTS``: it saves no row and starts no
    workflow.

    A webhook publishes in the session of its delivery, so the rows stay and the runs
    start only when it commits. A watcher publishes in the body of its run. There the
    rows are one checkpoint, as ``run_recorded`` says, and DBOS records each start as a
    child of the run, so a replay saves no row and starts no run again."""
    if any(read_event_value(published, field) is value for field, value in DROPPED_EVENTS.items()):
        return
    listed = await run_recorded(
        f"{name}.rows", lambda session: take_event(session, name, published)
    )
    await start_from_trigger(listed, f"The event {name}")


async def take_event(session: AsyncSession, name: str, published: dict) -> list[dict]:
    """Save the rows of the event ``name`` with the values ``published``, and list what
    the event starts, each start as ``start_listed`` takes it. A record or a workflow
    takes the event when its filters equal the values of ``published``.

    Each record with ``saves``, in the order of the records of its file, saves one row
    as ``save_row`` says. A workflow with a record starts on each row whose key equals
    the value of the event with the name of the key, in the order of the ids, so a
    workflow finds the row that the same event saved. A key typed with a service takes
    the value ``sign_in``, which the event of a watcher on a sign-in gives, so such an
    event starts the workflow on the row of its sign-in. A value that does not fit the
    key names no row. Each run of ``onEvent`` waits its turn on its row, as the person
    of the delivery."""
    listed = []
    for app in registry.app_registry.all():
        if app.has_app_file:
            for record in app.manifest.records:
                if not record.saves or name not in record.saves.on_event:
                    continue
                filters = record.saves.on_event[name]
                if any(
                    read_event_value(published, field) != value for field, value in filters.items()
                ):
                    continue
                listed += await save_row(session, app, record, name, published)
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
                    python_types.value_type(key, listener.records)
                ).validate_python(value)
            except pydantic.ValidationError:
                continue
            table = listener.subject.__table__
            rows = (
                await session.scalars(
                    select(listener.subject).where(table.c[key.name] == value).order_by(table.c.id)
                )
            ).all()
        for row in rows:
            listed.append(
                await get_event_start(session, listener, published, row, waits_its_turn=True)
            )
    return listed


async def get_event_start(
    session: AsyncSession,
    listener: type[Workflow],
    published: dict,
    row: models.StoredSubject | None,
    *,
    waits_its_turn: bool,
) -> dict:
    """The start of ``listener``, the workflow of a file, on ``row`` for an event with the
    values ``published``, as ``check_listed`` gives it. Each input that is no field of
    the record takes the value of the event with its name, when that value is not
    empty."""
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
    start = get_listed_start(
        listener, row, inputs=given, account_id=None, waits_its_turn=waits_its_turn
    )
    return await check_listed(session, start, row)


async def save_row(
    session: AsyncSession, app: type[App], record: schemas.Record, name: str, published: dict
) -> list[dict]:
    """Save one row of ``record``, a record of the App file of ``app``, from the event
    ``name`` with the values ``published``, and list what the row starts, each start as
    ``start_listed`` takes it. Each field named like a field of the event takes its
    value, read as the type of the field, when the delivery has it, also when it is
    empty. A ``many`` field that lists a record takes nothing. A row with the key of the
    event takes the values that differ. Else Druks adds the row, and two deliveries with
    one new key make one row: the second one updates it.

    A new row starts each workflow that runs ``onRecordAdd`` on the record, as
    ``get_event_start`` says. A changed row starts the workflows that the change starts,
    as ``list_change_starts`` says. An empty key, a value that does not fit its field,
    and a link that names no row save nothing, start nothing and give one log line."""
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
        return []
    body_model = python_types.create_model(
        f"save_{models.snake_name(record.name)}",
        {field.name: (python_types.value_type(field, records) | None, None) for field in saved},
        python_types.ManifestInput,
    )
    links = [field for field in record.fields if field.type in records and not field.many]
    try:
        values = body_model.model_validate(given).model_dump(exclude_unset=True)
        columns = values | await actions.get_link_columns(
            session, module, table, links, records, values
        )
    except pydantic.ValidationError as error:
        logger.info("The event %s saved no %s: %s", name, record.name, get_reasons(error))
        return []
    except HTTPException as error:
        logger.info("The event %s saved no %s: %s", name, record.name, error.detail)
        return []
    row_id = await session.scalar(
        pg_insert(table).values(columns).on_conflict_do_nothing().returning(table.c.id)
    )
    if row_id:
        await actions.set_timers(
            session, module, manifest.workflows, record, row_id=row_id, values=columns
        )
        added = await session.get(model, row_id)
        return [
            await get_event_start(
                session,
                app.workflows.get(f"{app.name}.{workflow.name}"),
                published,
                added,
                waits_its_turn=False,
            )
            for workflow in manifest.workflows
            if workflow.record == record.name and workflow.runs.on_record_add
        ]
    row_id = await session.scalar(select(table.c.id).where(table.c[key.name] == values[key.name]))
    changed = await actions.update_row(
        session, module, manifest.workflows, record, records, row_id=row_id, values=values
    )
    return await list_change_starts(session, module, manifest.workflows, records, changed)


async def list_tick_starts(
    self: Workflow, workflow: schemas.AppWorkflow, records: dict[str, schemas.Record]
) -> dict:
    """List one start of the workflow of ``self`` for each row of its record that a tick
    starts, in the order of the ids, with no input, as the owner of the row when the row
    belongs to one account, else as the default account. A row with an empty need gets no
    run. This is the step ``schedule.tick`` of the cron of ``workflow``. It starts
    nothing: ``run_tick`` starts each run in its body.

    A row of a record with a ``repository`` field that holds a value starts only when its
    repository has a commit that no run covers. The newest run of the workflow on the row
    that did not fail covers it: a run that waits, or works with no pin yet, pins the
    newest commit when it gets there, and a run with a pin covers the head of the default
    branch when its pin names this repository at that commit.

    The tick reads the rows and the runs, then reads the heads at GitHub with no
    transaction open. It writes nothing, so a step that runs again lists the same rows.

    Each row shows by its key, or by "row <id>" when it belongs to one account. Give the
    starts, each as ``start_listed`` takes it and with how its row shows as ``name``; the
    rows not started, each with its empty needs; the rows whose repository has no new
    commit, each with the commit that its newest run pinned, or None when that run has
    not pinned yet; and the rows whose head GitHub did not give, each with the reason."""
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
    # The start of each row with no empty need, by the id of the row.
    starts = {}
    ready = []
    async with step_session() as session:
        rows = (await session.scalars(select(cls.subject).order_by(cls.subject.id))).all()
        repos = {}
        if repository:
            repos = dict((await session.execute(select(table.c.id, table.c[repository]))).all())
        for row in rows:
            needs = await actions.list_empty_needs(
                session, module, workflow, records, python_types.ManifestInput(), row
            )
            if needs:
                not_started.append({"id": row.id, "key": name(row), "needs": needs})
                continue
            starts[row.id] = get_listed_start(cls, row, inputs={}, account_id=row.owner_id) | {
                "name": name(row)
            }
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
    async with step_session() as session:
        # A row removed since the first read is gone, and gets no run.
        kept = await session.scalars(
            select(cls.subject.id).where(cls.subject.id.in_(ready)).order_by(cls.subject.id)
        )
        listed = [starts[row_id] for row_id in kept]
    unchanged.sort(key=lambda entry: entry["id"])
    return {
        "starts": listed,
        "empty_needs": not_started,
        "up_to_date": unchanged,
        "not_checked": unread,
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
    ``schedule.tick``, and start each run that the step lists, as ``start_from_trigger``
    says. DBOS records each start as a child of the tick, so a replay starts no run
    again. Set the result as the event ``rows`` of the tick in portable JSON, which the
    Schedules page reads: the rows started, each with its run, and what the step gives
    for the other rows."""
    # A tick has no run, so the step runs on a bare instance, which holds nothing.
    listed = await getattr(cls(), "schedule.tick")()
    started = await start_from_trigger(listed["starts"], f"The tick of {cls.kind}")
    result = {
        "started": [
            {"id": entry["row"], "key": entry["name"], "run": entry["run"]} for entry in started
        ],
        "empty_needs": listed["empty_needs"],
        "up_to_date": listed["up_to_date"],
        "not_checked": listed["not_checked"],
    }
    await DBOS.set_event_async(
        "rows", result, serialization_type=WorkflowSerializationFormat.PORTABLE
    )


async def list_timer_starts(
    self: Workflow,
    workflow: schemas.AppWorkflow,
    *,
    row_id: int,
    time: datetime,
    account_id: str | None,
) -> list[dict]:
    """List the start of the workflow of ``self`` on the row with the id ``row_id``, with
    no input, as the account ``account_id``, when the ``time`` field that ``onSchedule``
    names still holds ``time``. A removed row, and a field that holds another time or
    none, list nothing. This is the step ``schedule.time`` of the timer that
    ``actions.set_timers`` sets. It writes nothing and starts nothing: ``run_timer``
    starts the run in its body.

    A timer with no account, which ``set_held_timers`` sets, starts as the owner of the
    row when the row belongs to one account, else as the default account, as a tick does.
    A row with an empty need holds that as the ``reason`` of its start."""
    cls = type(self)
    async with step_session() as session:
        table = cls.subject.__table__
        held = await session.scalar(
            select(table.c[workflow.runs.on_schedule]).where(table.c.id == row_id)
        )
        # A removed row holds no time. Python compares two times by their instant.
        if held == time:
            row = await session.get(cls.subject, row_id)
            start = get_listed_start(cls, row, inputs={}, account_id=account_id or row.owner_id)
            return [await check_listed(session, start, row)]
    return []


@DBOS.workflow(name=TIMER_WORKFLOW)
async def run_timer(kind: str, row_id: int, time: str, account_id: str | None) -> None:
    """The timer that ``actions.set_timers`` sets. Run the step ``schedule.time`` of the
    workflow ``kind``, and start the run that the step lists, as ``start_from_trigger``
    says. DBOS records the start as a child of the timer, so a replay starts no run
    again. A workflow that the files no longer hold, or that no longer runs on a ``time``
    field, starts nothing, and the timer finishes."""
    workflow = registry.get_workflow(kind)
    if workflow and hasattr(workflow, "schedule.time"):
        # A timer has no run, so the step runs on a bare instance, which holds nothing.
        listed = await getattr(workflow(), "schedule.time")(
            row_id, datetime.fromisoformat(time), account_id
        )
        await start_from_trigger(listed, f"The timer of {kind}")


async def set_held_timers(app: type[App]) -> None:
    """The ``on_startup`` of an App file. Set the timer of each row that holds a time
    ahead in the ``time`` field that the ``onSchedule`` of a workflow names, as
    ``actions.set_timers`` does for a write. A row that has its timer keeps it, with the
    account of its write. A timer set here has no account, as the row does not record who
    wrote the time, so ``list_timer_starts`` lists its run as the owner of the row, else as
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
