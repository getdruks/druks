"""How a run of a workflow of a manifest file goes through its steps. The first checkpoint
of a run, ``<kind>.run.values``, reads the values that each step reads as ``workflow``,
so a replay reads the same values. A run of a workflow with an ``agent`` then finds that
saved agent in ``<kind>.run.agent``, so a replay and a retry keep the agent. When the
workflow has outputs, and the run has no conversation and no caller, the body then starts
a chat with the agent in ``chat.start_workflow_conversation``. Before each step and after
the last one, such a run shows its steps as its status in that chat, in a checkpoint
``report``. A run with a
repository then reads the commit that it works at in ``<kind>.run.repository``, as
``pin_repository`` says. A step is two
checkpoints of the run: ``<kind>.step.<name>``, which fills its values and runs its
script, and ``<kind>.step.<name>.write``, which saves the answer. So a replay does not
run a finished step again, a write that runs again saves the answer that the script
gave, and a step that the run skipped stays skipped. An ``instruction`` step, and a
``uses`` step on a Step file with a ``prompt``, is three: ``<kind>.step.<name>.read``,
the call ``<kind>.step.<name>``, and ``<kind>.step.<name>.write``. An ``ask`` step is
the checkpoint ``<kind>.step.<name>.read``, and then the run waits on the gate
``ask``. With ``approves``, the run saves the approval in ``<kind>.step.<name>.write``
after Approve, with each text that the person changed in the question. A ``uses`` step
on a Workflow file is two: ``<kind>.step.<name>.read``, which lists the start of the
workflow of that file, and ``<kind>.step.<name>.write``, which saves its outputs.
Between them the body starts that workflow and waits for it. With ``forEach``, the read
lists one start for each item, ``<kind>.step.<name>.for_each`` checks the starts of one
pass, and the body starts each workflow and then waits for all of them. A step
with an ``actor`` starts with one more checkpoint, ``<kind>.step.<name>.actor``, which
finds the sign-ins of that user, as ``find_user_sign_ins`` says. While the user has none
that allows the app, the run waits on the gate ``ask`` and then reads them again. A
``call`` step is two checkpoints, as a step with a script: ``<kind>.step.<name>`` calls
the client of the service and holds its answer. With ``repeat``, each try has its own
checkpoints. The write also keeps the answer of ``until``. Each wait has its own
checkpoint. A step with ``announce`` ends with the checkpoint
``<kind>.step.<name>.announce``, which fills the sentence. After a request for changes,
the run does the steps again. A step that it then skips has the checkpoint
``<kind>.step.<name>.left_out``, which empties what the step gave before. In a workflow
with no repository, a step with a GitHub sign-in whose answer is from an agent gets its
token in the checkpoint ``<kind>.step.<name>.github``. A step with a script gets the
token in the checkpoint of its script.

In the app server, core does each part that needs a sandbox, a sign-in, a client, a saved agent
or the commit of a repository. ``step.<name>`` then gives the script or the call of the step as
``work``, the body asks core for its answer, and ``step.<name>.write`` saves the answer.

No checkpoint starts a run. A checkpoint lists what its work starts, as
``get_listed_start`` says, and the body starts it, as ``start_listed`` says."""

import copy
import inspect
import logging
import posixpath
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, NoneType
from typing import Annotated
from zoneinfo import ZoneInfo

import jinja2
import pydantic
from dbos import DBOS, StepOptions, WorkflowSerializationFormat
from dbos import error as dbos_error
from fastapi import HTTPException
from githubkit.exception import RequestError, RequestFailed
from pydantic_core import to_json, to_jsonable_python
from sqlalchemy import delete, func, insert, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import druks.workflows
from druks import models, registry, ui
from druks.accounts.models import Account
from druks.agents.constants import AGENT_EVENT
from druks.agents.models import Agent
from druks.app_server.errors import dump_error
from druks.app_server.replay import current_replay
from druks.app_server.schemas import SavedFile
from druks.apps import App
from druks.chat.service import start_workflow_conversation
from druks.core.models import uuid7_str
from druks.durable import FatalError, Run, RunState
from druks.durable.engine import autocommit_session, bound_session, step_session
from druks.events.models import Event
from druks.exceptions import PermissionDenied
from druks.files import File
from druks.files.exceptions import FileError
from druks.files.models import FileRecord
from druks.prompts.resolver import TemplateTime, get_template_from_text
from druks.sandbox import repo as checkout
from druks.sandbox.constants import EXEC_TIMEOUT_SECONDS
from druks.sandbox.datastructures import SandboxSecret
from druks.sandbox.exceptions import CommitNotFoundError, SandboxDownloadError
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import exceptions as service_errors
from druks.services.base import Connection, Service, ServiceField
from druks.services.constants import NO_SIGN_IN_CLIENT
from druks.services.github import Github
from druks.services.github.exceptions import (
    GitHubOwnerUnknownError,
    GitHubUnavailableError,
    RepositoryNotFoundError,
)
from druks.signals import publish
from druks.webhooks import WebhookEvent
from druks.workflows import AskReply, Workflow, step
from druks.workspaces import RepoWorkspace

from . import actions, constants, pages, python_types, schemas, spec
from .check import get_field_reads, is_cron
from .contracts import ManifestOutput, StoredFile
from .datastructures import EventSignIn, NoBox
from .exceptions import StartRefusedError, StepCheckError, StepStoppedError

logger = logging.getLogger(__name__)


class PinnedWorkspace(RepoWorkspace):
    """The checkout of the repository of a run of a file, at the commit that the run
    pinned when it started. Its box holds one GitHub token, which reaches only that
    repository: the token of the sign-in that the step acts with, or else the token of
    the GitHub App when the App covers the repository. The token only reads, unless the
    step names ``github.write``. With no sign-in and no App that covers the repository,
    the box holds no GitHub token. Git then reads a public repository with no token, and
    nobody authors its commits."""

    def __init__(self, subject) -> None:
        super().__init__(subject)
        # The run sets its pin, and the step its sign-in, before the step asks for a box.
        workflow = druks.workflows.current_workflow.get()
        self.pin = workflow.pin
        self.github_sign_in = workflow.github_sign_in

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
        workflow = druks.workflows.current_workflow.get()
        pin = workflow.pin
        if not workflow.github_sign_in and not pin["covered"]:
            if workflow.github_access == "write":
                raise FatalError(
                    f"The GitHub App does not cover the repository '{pin['repo']}'. "
                    "Install the App on the repository or remove 'github.write'."
                )
            return []
        return [
            await cls.github.get_sandbox_secret(
                (pin["repo"],), access=workflow.github_access, sign_in_id=workflow.github_sign_in
            )
        ]

    async def clone(self) -> None:
        if self.github_sign_in:
            # Git copies the co-author hook from the box when it clones the repository.
            connection = await Connection.get_or_none(self.github_sign_in)
            await self.github.prepare_sandbox(self.host, connection)
        try:
            if self.pin["covered"] and not self.github_sign_in:
                await super().clone()
            else:
                # Only a clone as the App can retry with a new App token.
                await checkout.ensure(
                    self.host,
                    repo_url=f"https://github.com/{self.repo}",
                    ref=None,
                    target_path=self.repo_path,
                    commit=self.commit,
                )
        except CommitNotFoundError as error:
            raise FatalError(
                f"The commit {self.commit} that the workflow uses is no longer in the "
                f"repository '{self.repo}', for example after a force push. Start the "
                "workflow again."
            ) from error

    async def prepare(self) -> None:
        if self.pin["covered"] and not self.github_sign_in:
            await super().prepare()
        else:
            await self.clone()


def declare_steps(
    workflow: spec.AppWorkflow | spec.Workflow,
    *,
    records: dict[str, spec.Record],
    workflows: list[spec.AppWorkflow],
    instructions: dict[str, spec.Instruction],
    step_files: dict[str, spec.Step],
    workflow_files: dict[str, spec.Workflow],
    givers: list[spec.Entry],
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

    A workflow with an ``agent`` then finds the saved agent with that slug, in one
    checkpoint, before a box starts. Each step that an agent answers runs as that agent:
    an ``instruction`` step, and a ``uses`` step on a Step file with a ``prompt``. The
    run fails there when no agent has the slug, or when the agent is private.

    The body then goes through the steps from the top. It calls the instruction of an
    ``instruction`` step itself, between the two ``@step`` methods of that step, because
    a call inside a ``@step`` does not wait for quota. It calls the instruction of a
    Step file with a ``prompt`` the same way. Each answer of a step stays in
    the run until a request for changes makes the run do the step again, and a later step
    reads it as ``workflow.<name>``. After a step that wrote
    fields of the record or changed a list of rows, the body records a feed line
    with their names. After a step that its ``needs`` or ``when`` skipped, the body
    records a feed line with the name of the step, and the run has no answer of that step.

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
    It holds each text that the person can edit apart, with the name, the label, the
    type and the longest length of its field. Such a text is a ``text`` or a
    ``markdown`` field with ``editable`` and no ``choices``, that the approval of the
    step covers. After ``continue``, one write saves the texts that the person changed
    and the approval. The ask of a step with ``approves`` also holds each value that the
    approval covers, as ``get_covered_values`` gives it. When a person approves, the
    class method ``list_changed_fields`` compares these values with the row.
    With ``requestChanges``, the ask also has the control ``request_changes``, with a
    note. After it, the body records a feed line with the name of the person and the
    note, saves no approval, and does each step again from the step that
    ``requestChanges`` names, which reads the note as ``workflow.note``.
    After ``continue``, a later step reads ``workflow.answers``: one text for each
    question, in the order of the questions, and an empty text for a question with no
    answer. After ``stop``, the body records a feed line with the name of the person,
    and the run ends there. The run also ends there, and asks nobody, when each value
    that the step names is empty.

    At a step with an ``actor``, the run waits the same way for the user that the step
    acts as, while that user allows the app on no sign-in, as ``declare_step`` says.
    ``stop`` ends the run there, with the same feed line.

    When a workflow names the workflow in ``onWorkflowFinished``, the body ends with the
    step ``run.listeners``, as ``list_finish_starts`` says. The body then starts each run
    that the step lists, and records one feed line for each workflow that did not start.
    A run that a person stopped skips both.

    The body returns the outputs of the workflow that the run wrote."""
    record = records[workflow.record] if workflow.record else None
    columns = [
        field
        for field in (record.stored_fields if record else [])
        if not (field.many and field.type in records)
    ]
    column_names = {field.name for field in columns}
    approvals = {field.name: field for field in columns if field.type == "approval"}
    field_inputs = [entry for entry in workflow.inputs if entry.name in column_names]
    link_keys = {
        field.name: records[field.type].key_field.name for field in columns if field.type in records
    }
    file_names = {field.name for field in columns if field.type == "file"}
    file_inputs = {
        entry.name for entry in workflow.inputs if entry.type == "file" or entry.name in file_names
    }

    def read_field_inputs(row: dict, given: dict) -> tuple[dict, dict]:
        """For each input named like a field of the record, with ``row``, the fields of the
        row, and ``given``, the inputs that the start gave: the value of each input that
        ``given`` leaves out, which is the field, or else its ``default`` when the field is
        empty too, and each input that ``given`` gives with another value than the field.
        A link gives the key of its row. A start gives a file by its id, and the field gives
        the file as ``read_record`` reads it."""
        taken = {}
        changed = {}
        for entry in field_inputs:
            stored = row.get(entry.name)
            if entry.name in link_keys:
                stored = stored[link_keys[entry.name]] if stored else None
            if entry.name in given:
                held = stored
                if stored and entry.name in file_names:
                    held = stored["id"]
                # Two times with other offsets can be one time.
                if given[entry.name] != held:
                    changed[entry.name] = given[entry.name]
            elif is_empty(stored) and "default" in entry.model_fields_set:
                taken[entry.name] = entry.default
            else:
                taken[entry.name] = to_jsonable_python(stored)
        return taken, changed

    async def read_values(self: Workflow) -> dict:
        values = self.input.model_dump(mode="json")
        given = self.input.model_dump(exclude_none=True)
        fields = {}
        starts = []
        async with step_session() as session:
            row = await self.subject if record else None
            values |= await read_run_times(session, self)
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
            # The run reads a file that the start gave as what the file is, as a row holds it.
            for name in file_inputs & given.keys():
                values[name] = StoredFile.model_validate(
                    await session.get(FileRecord, given[name])
                ).model_dump()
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

    async def read_repository(self: Workflow, values: dict) -> str | None:
        if repository_field:
            # The row, after the first checkpoint wrote to it what the start gave.
            async with step_session() as session:
                module = sys.modules[type(self).__module__]
                row = await self.subject
                return (await read_record(session, module, record, records, row.id))[
                    repository_field.name
                ]
        return values[repository_input.name]

    async def pin_repository(self: Workflow, values: dict) -> dict | None:
        """The pin of the run, as ``get_pin`` gives it for the repository of the run."""
        return await get_pin(await read_repository(self, values))

    async def find_run_agent(self: Workflow, values: dict) -> str:
        """The id of the saved agent that the workflow names, or that the input or the
        field that ``agent`` reads names. ``values`` are the values of the start."""
        slug = workflow.agent
        if agent_read := workflow.agent_read:
            root, name = agent_read
            if root == "workflow":
                slug = values[name]
            else:
                async with step_session():
                    slug = (await self.subject).read_value(name)
            if not slug:
                source = workflow.agent_source
                raise FatalError(
                    f"The workflow '{self.kind}' takes its agent from the {source}, "
                    f"and the {source} is empty. Give it the slug of an agent, then "
                    "start the workflow again."
                )
        return await find_agent(self.kind, slug, source=workflow.agent_source)

    async def save_version(self: Workflow, value: str, version: str) -> None:
        """Save ``value`` and its ``version`` on the row as what this workflow last
        finished on, which the next tick compares, as ``list_tick_starts`` says."""
        subject = type(self).subject
        saved = func.coalesce(subject.versions, literal({}, JSONB))
        async with step_session() as session:
            row = await self.subject
            await session.execute(
                update(subject)
                .where(subject.id == row.id)
                # A run that finishes changes nothing that a person sees on the row.
                .values(
                    versions=saved.op("||", return_type=JSONB)(
                        literal({self.kind: {"value": value, "version": version}}, JSONB)
                    ),
                    updated_at=subject.updated_at,
                )
            )

    # A step is the attribute ``step.<name>``, so this name is the name of no step.
    attributes = {"run.values": step(read_values)}
    # What the body runs of each step, by the name of the step. An ``ask`` step has one
    # only to save its approval.
    runs = {}
    # What ``try_step`` runs of each step, the part that holds its script, and the values
    # that a run has before it, by the name of the step.
    trials = {}
    known = constants.FACTS | {entry.name for entry in workflow.inputs}
    # A workflow with ``requestChanges`` has the note of the person, null until a request.
    empty_note = {}
    if workflow.can_request_changes:
        empty_note["note"] = None
        known.add("note")
    step_names = [workflow_step.name for workflow_step in workflow.steps]
    if workflow.agent:
        attributes["run.agent"] = step(find_run_agent)
    if repository_field or repository_input:
        attributes["run.repository"] = step(pin_repository, retries=4)
        # The app server reads the name, and core reads the commit.
        attributes["run.repository.read"] = step(read_repository)
    if workflow.runs.skip_unchanged:
        attributes["run.version"] = step(save_version)
    asked = {}
    record_holders = {field.name: field.type for field in columns}
    holders = record_holders or {entry.name: entry.type for entry in workflow.inputs}
    for workflow_step in workflow.steps:
        editable_fields = {}
        if workflow_step.approves:
            fields = record.get_editable_fields(approvals[workflow_step.approves])
            editable_fields = {name: fields[name] for name in workflow_step.ask if name in fields}
        other_values = [
            (name, spec.find_asked(name, workflow, records, givers))
            for name in workflow_step.ask
            if name not in editable_fields
        ]
        asked[workflow_step.name] = other_values, editable_fields
        instruction = instructions.get(workflow_step.instruction)
        # The one read of ``uses``: each other place takes the Step file or the Workflow
        # file from here.
        step_file = step_files.get(workflow_step.uses)
        workflow_file = workflow_files.get(workflow_step.uses)
        step_givers = givers
        if workflow_step.for_each:
            step_givers = workflow_file.list_typed_outputs(step_files, workflow_files)
        holder = step_file or workflow_step
        outputs = [
            *workflow_step.outputs,
            *(instruction.outputs if instruction else []),
            *(step_file.outputs if step_file else []),
            *(workflow_file.outputs if workflow_file else []),
        ]
        methods, runs[workflow_step.name], get_skip_reason, shape, try_answer = declare_step(
            workflow_step,
            record=record,
            columns=columns,
            asked_values=other_values,
            editable_fields=editable_fields,
            link_keys=link_keys,
            records=records,
            workflows=workflows,
            instruction=instruction,
            step_file=step_file,
            workflow_file=workflow_file,
            holder=holder,
            holders=holders,
            outputs=outputs,
            givers=step_givers,
        )
        # Workflow makes each @step of the class a checkpoint named after its attribute.
        # A name with a dot is no Python name, so it never hides a method of Workflow.
        attributes |= {name: step(method) for name, method in methods.items()}
        trials[workflow_step.name] = (get_skip_reason, shape, try_answer, holder, set(known))
        known |= {output.name for output in outputs}
        if workflow_step.ask:
            known.add("answers")

    async def run_multistep(self: Workflow, **inputs) -> dict:
        read = await getattr(self, "run.values")()
        values = empty_note | read["values"]
        if read["written"]:
            await self._announce(
                "fields.written",
                {"summary": f"inputs: {', '.join(read['written'])}"},
                is_feed_only=True,
            )
        await start_from_run(self, read["starts"])
        # Each agent step of the run reads the agent, on each replay too.
        self.agent_id = None
        # The lines of the inputs, for the first message of the chat that gets the outputs.
        input_lines = get_input_lines(workflow.inputs, values) if workflow.outputs else None
        # Only the start of a run gives it a conversation, so a replay and a retry make
        # the same choice here.
        has_status = False
        replay = current_replay.get()
        if workflow.agent and replay:
            if workflow.agent_read:
                raise FatalError(
                    f"The workflow '{self.kind}' takes its agent from the "
                    f"{workflow.agent_source}, and the app server cannot do that yet. Give "
                    "'agent' the slug of an agent."
                )
            self.agent_id = await replay.ask_core("agent", workflow.agent, input_lines=input_lines)
        elif workflow.agent:
            self.agent_id = await getattr(self, "run.agent")(values)
            has_status = await record_agent(self, input_lines)
        pin = None
        if replay and (repository_field or repository_input):
            if repo := await getattr(self, "run.repository.read")(values):
                pin = await replay.ask_core("pin", repo)
        elif repository_field or repository_input:
            try:
                pin = await getattr(self, "run.repository")(values)
            except dbos_error.DBOSMaxStepRetriesExceeded as error:
                # DBOS tries the read again on each failure, and keeps them. The last one
                # says why the run stops.
                raise error.errors[-1] from error
        if pin:
            # Each box of the run reads the pin, on each replay too.
            self.pin = pin
            # Only core knows the sign-in of a step in the app server.
            self.github_sign_in = None
            self.workspace_class = PinnedWorkspace
        # A step answer joins ``values``, so the inputs of the run are kept before.
        held = {entry.name: values[entry.name] for entry in workflow.inputs}
        # The step that gave each value last, by the name of the value.
        given_by = {}
        # What the status in the chat says of each step that ended, by the name of the step.
        ended = {}
        is_stopped = False
        position = 0
        while position < len(workflow.steps):
            workflow_step = workflow.steps[position]
            position += 1
            if has_status:
                # After a request for changes, the steps from the named step are not finished.
                ended = {name: ended[name] for name in step_names[: position - 1]}
                running = {workflow_step.name: ui.StatusValue("running", tone="active")}
                await report_steps(self, workflow.steps, ended | running)
            ended[workflow_step.name] = ui.StatusValue("finished", tone="success")
            # What each value that the step gave before a request for changes falls back to
            # when the new answer leaves it out: the input of that name, or nothing.
            fallbacks = {
                name: held.get(name)
                for name, giver in given_by.items()
                if giver == workflow_step.name
            }
            if workflow_step.ask:
                result = None
                given = await getattr(self, f"step.{workflow_step.name}.read")(values)
                if given:
                    shown = {
                        name: read_value(name, given, set(link_keys)) for name in workflow_step.ask
                    }
                    other_values, editable_fields = asked[workflow_step.name]
                    # A run that parked before a checkpoint kept the names has none, and
                    # shows the IDs.
                    accounts = given.get("accounts", {})
                    questions, blocks = get_asked(other_values, shown, records, accounts)
                    editable_texts = [
                        {
                            "name": name,
                            "label": field.get_label(),
                            "type": field.type,
                            "max_length": field.max_length or constants.MAX_LENGTHS[field.type],
                            "value": shown[name],
                        }
                        for name, field in editable_fields.items()
                        if not is_empty(shown[name])
                    ]
                    if not (questions or blocks or editable_texts):
                        ended[workflow_step.name] = ui.StatusValue("skipped")
                        break
                    request = {
                        "presentation": "in_app",
                        "label": workflow_step.get_label(),
                        # The question of an approval reads Approve and Reject.
                        "approves": workflow_step.approves,
                        # Run.get_ask gives the last document of the run to an ask that names none.
                        "artifact_id": None,
                        "questions": [
                            {"id": str(number), "prompt": question, "options": []}
                            for number, question in enumerate(questions)
                        ],
                    }
                    if blocks:
                        request["context"] = blocks
                    if editable_texts:
                        request["editable_texts"] = editable_texts
                    if workflow_step.approves:
                        # Approve compares them with the row, as ``list_changed_fields`` says.
                        request["covered_values"] = record.get_covered_values(
                            approvals[workflow_step.approves], shown
                        )
                    gate = AskReply
                    if workflow_step.request_changes:
                        gate = druks.workflows.AskReplyWithNote
                    reply = await gate.wait(input_request=request)
                    if reply.action == "request_changes":
                        await announce_request_for_changes(
                            self, workflow_step.name, reply.answered_by, reply.note
                        )
                        values["note"] = reply.note
                        position = step_names.index(workflow_step.request_changes)
                        continue
                    if reply.action == "stop":
                        await announce_stop(self, workflow_step.name, reply.answered_by)
                        is_stopped = True
                        break
                    # The person answers only the questions that they choose.
                    answers = [
                        reply.answers.get(str(number), "") for number in range(len(questions))
                    ]
                    result = {"answer": {"answers": answers}}
                    if workflow_step.approves:
                        field = approvals[workflow_step.approves]
                        approved = await runs[workflow_step.name](
                            self,
                            {
                                "by": reply.answered_by,
                                "values": record.get_covered_values(field, shown | reply.edits),
                            },
                            reply.edits,
                        )
                        # Only an input or an earlier output also has a value in the workflow.
                        # An edited text stays the answer of the step that wrote it.
                        values |= {
                            name: text
                            for name, text in approved["answer"].items()
                            if name in values
                        }
            else:
                try:
                    result = await runs[workflow_step.name](self, values, fallbacks)
                except StepStoppedError as stopped:
                    await announce_stop(self, workflow_step.name, stopped.answered_by)
                    ended[workflow_step.name] = ui.StatusValue("skipped")
                    is_stopped = True
                    break
            answer = result["answer"] if result else {}
            values |= fallbacks | answer
            given_by = {
                name: giver for name, giver in given_by.items() if name not in fallbacks
            } | dict.fromkeys(answer, workflow_step.name)
            if not result:
                ended[workflow_step.name] = ui.StatusValue("skipped")
                await self._announce(
                    "step.skipped", {"summary": workflow_step.name}, is_feed_only=True
                )
            elif workflow_step.announce:
                summary = await getattr(self, f"step.{workflow_step.name}.announce")(values)
                await self.announce("step.announced", step=workflow_step.name, summary=summary)
        if has_status:
            await report_steps(self, workflow.steps, ended)
        if workflow.runs.skip_unchanged and pin:
            await getattr(self, "run.version")(pin["repo"], pin["commit"])
        outputs = {
            output.name: values[output.name]
            for output in workflow.outputs
            if output.name in given_by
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

        Return ``{"skipped": reason}`` when its ``needs`` or ``when`` skip the step,
        ``{"prompt": ..., "outputs": ...}`` for a step that an agent answers, with the
        prompt that the agent would get and the JSON schema of its answer, and
        ``{"answer": ...}`` for each other step. No agent is called. A sample with a name
        that the step cannot read raises ``StepCheckError``. The step is no ``ask`` step."""
        get_skip_reason, shape, try_answer, holder, before = trials[name]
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
        elif record and (
            extra := sorted(set(row) - {field.name for field in record.stored_fields})
        ):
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
        now = TemplateTime.now(UTC)
        values = empty_note | {entry.name: None for entry in workflow.inputs}
        values |= {
            "started_at": now.astimezone(ZoneInfo(self.account.local_timezone)).isoformat(),
            "since": None,
        }
        values |= read_field_inputs(row, given_values)[0]
        values |= given_values
        given = {"record": row if record else None, "workflow": values, "now": now}
        if reason := await get_skip_reason(given):
            return {"skipped": reason}
        given = await shape(self, given)
        if holder.run and (repository_field or repository_input):
            if repository_field:
                repo = row.get(repository_field.name)
            else:
                repo = values[repository_input.name]
            pin = await get_pin(repo)
            if pin:
                self.pin = pin
                self.workspace_class = PinnedWorkspace
        return await try_answer(self, given)

    async def list_changed_fields(
        cls: type[Workflow], session: AsyncSession, *, row_id: int, approves: str, shown: dict
    ) -> dict[str, str]:
        """The label of each value of ``shown`` that the row no longer holds, by the name of
        its field. ``shown`` holds values of the approval ``approves``, which a question asks
        for, as ``get_covered_values`` gives them. A change of the file can take a field out
        of the approval while the question is open."""
        table = cls.subject.__table__
        query = actions.select_rows(record, table).where(table.c.id == row_id)
        row = (await session.execute(query)).mappings().one()
        covered = record.get_covered_values(approvals[approves], row)
        fields = record.fields_by_name
        return {
            name: fields[name].get_label()
            for name, value in shown.items()
            if name in covered and covered[name] != value
        }

    attributes["run_multistep"] = run_multistep
    attributes["try_step"] = try_step
    attributes["list_changed_fields"] = classmethod(list_changed_fields)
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

            async def read_time(
                self: Workflow, row_id: int, time: datetime, account_id: str | None
            ) -> list[dict]:
                starts = await list_timer_starts(
                    self, workflow, row_id=row_id, time=time, account_id=account_id
                )
                return await name_accounts(starts)

            # A timer starts its run once, so a failure that passes gets more attempts.
            attributes["schedule.time"] = step(read_time, retries=4)
    return attributes


def declare_step(
    workflow_step: spec.WorkflowStep,
    *,
    record: spec.Record | None,
    columns: list[spec.Field],
    asked_values: list[tuple[str, spec.Entry]],
    editable_fields: dict[str, spec.Field],
    link_keys: dict[str, str],
    records: dict[str, spec.Record],
    workflows: list[spec.AppWorkflow],
    instruction: spec.Instruction | None,
    step_file: spec.Step | None,
    workflow_file: spec.Workflow | None,
    holder: spec.Step | spec.WorkflowStep,
    holders: dict[str, str],
    outputs: list[spec.Output],
    givers: list[spec.Entry],
) -> tuple[dict[str, Callable], Callable | None, Callable, Callable, Callable | None]:
    """The methods that run ``workflow_step``, by the name of their attribute. Each one
    becomes a ``@step``. DBOS keeps a step result with pickle, so the step returns its
    answers as plain JSON. ``holder`` is the part that holds the ``run``, the ``prompt`` and the
    ``secrets`` of the step: ``step_file``, or else the step itself. ``holders`` gives
    the type of each value that can hold the sign-in of a step: each field of the record,
    or else each input of a workflow with no record. ``outputs`` are the
    outputs of the step, of its instruction and of its Step file or its Workflow file.
    ``asked_values`` holds each name that an ``ask`` step shows as context or as a question,
    with the part that gives its type. The first checkpoint of such a step also keeps,
    under ``accounts``, the names of the accounts of each service that these values
    name, by the slug of the service.

    A step first reads ``{"record": ..., "workflow": ..., "now": ...}``: the row of the
    run, the values of the run and the time of the read. Each checkpoint reads them
    again, so the templates that one checkpoint fills read the same time. The first
    checkpoint does nothing else, and answers None, when a value that ``needs`` names is
    empty, as ``actions.is_empty_need`` says.
    A need names a value of the run, or else, when the run has none, a field of the
    record, also through one link, such as ``product.profile``. After ``needs``, a false
    ``when`` skips the step in the same way.

    A step with ``fail`` ends the run with the text of its template as the reason.

    For a step with ``remove``, ``step.<name>`` reads ``where`` once for each row in the
    list and keeps the keys of the rows that match. ``step.<name>.write`` removes
    those rows by key. A check gives the matching rows of the sample as ``removed``
    and removes no row.

    A step with ``run``, and a step with only ``value`` outputs, is two methods.
    ``step.<name>`` fills each output that has a ``value`` before a box starts. In a
    list of maps, each map is one row, and the step fills each template with the type
    of its field. An empty value fills nothing, as an output or a field that a script
    leaves out. A step with ``run`` then runs its script in a box of its own. The box
    gets the file of each ``file`` field that ``needs`` names, also through one link,
    and the field gives its ``path`` there.
    The script reads what the step read as JSON on stdin, and prints one JSON object with
    the outputs that have no ``value``. A ``file`` output that gives a path in the box is
    a new file, which Druks stores before it releases the box. ``step.<name>.write`` takes
    the answers and saves them. So a write that runs again saves the answer that the
    script gave, and runs no script.

    A step with ``call`` is two methods too. ``step.<name>`` fills each argument of ``with``
    and checks its type. It then calls the method of the client of the
    service, with no box. The client acts with the sign-in that the step gets for its
    ``access``, or with the card when the step has no ``access``.
    For an object, each output takes the key that ``from``
    names or its own name. A dot in ``from`` can select a key inside an object.
    A file argument gives the client the stored file. When the client gives
    a file, Druks stores it in this checkpoint and each file output takes its id.
    A call with no answer writes nothing. If the service refuses the call, the
    run fails with its reason. Each other error fails the run and says that the service may have
    done the call. ``step.<name>.write`` saves the answer, so a write that runs again calls
    nothing.

    With ``once``, Druks records the service title in a DBOS event before the call.
    Only a step with no saved answer reads the event. A retry starts at the failed
    step, so DBOS copies no event from that step to the new run.

    With ``repeat``, the write reads ``until`` after it saves the answer, with the
    ``now`` of the write. The body waits between tries with no box. A check with a sample
    reads ``until`` after one try and does not wait.

    A step with ``instruction``, the instruction of the file that it names, is two
    methods, and the body calls the instruction between them. ``step.<name>.read``
    returns what the step read, for the prompt. ``step.<name>.write`` takes that and the
    answer of the agent. An output that the agent answers with a null is an output that
    the step leaves out, but a null empties a ``file`` field. Druks fills each ``value``
    output after the answer, so its template reads the answer as ``workflow.<name>``.
    In the app server, ``step.<name>.fill`` gives the outputs before the write, so that core
    checks what the write saves.

    A step with ``ask`` has the method ``step.<name>.read``. The body asks the person
    with what the method returns. With ``approves``, ``step.<name>.write`` saves the
    approval of those values after Approve, with each text that the person changed.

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
    inputs of the file as those of a Step file, and returns the start in a list, as
    ``get_listed_start`` gives it, after ``check_listed``. ``step.<name>.write`` takes
    the outputs that the run of the file returned. The step fails the run when the
    workflow of the file does not start, fails or is stopped.

    With ``forEach``, ``step.<name>.read`` returns one start for each item of the list,
    with the item as the input that ``forEach`` names. ``step.<name>.for_each`` checks
    the starts of one pass, and the body starts them all before it waits for the first.
    ``step.<name>.write`` takes one list for each output of the file, in the order of
    the items. The step fails the run after each called run has ended, when one of them
    did not start, failed or was stopped. A retry starts only those again, as
    ``Run.retry`` says.

    A step with an ``actor`` acts as the user that the field or the input of that name
    holds. It does nothing, and answers None, when the value is empty. Else the method
    ``step.<name>.actor`` finds the sign-in of that user to each service of ``access``,
    as ``find_user_sign_ins`` says, before each other method of the step. While the user
    has no sign-in that allows the app, the body waits on the gate ``ask``, which only
    that user answers, and then calls the method again. ``stop`` raises
    ``StepStoppedError``. The box, or the client of a ``call``, gets the sign-ins that the
    method found.

    Druks checks the values and the answer against the outputs, and writes each one
    named like one of ``columns`` to that field of the row, unless it gives what the
    step read of the record. A link gives what the step read when it gives the key of
    the row that the step read. ``step.<name>`` returns the record that it read with
    its answers, so a write that runs again compares with the same record. A step with
    ``uses`` reads no record, so Druks writes each of its answers. An answer named like a
    ``many`` field of ``record`` that lists a record saves the rows of that field, as
    ``save_rows`` says. A step that ran answers its outputs as ``answer``, what the feed
    line of the step names as ``written``, and what ``list_change_starts`` gives for its
    change of the row as ``starts``.

    After a request for changes, a step gets ``fallbacks``: each name that it gave before,
    with the input of that name, or None. A name that the new answer leaves out, or gives
    as null, is one of ``left_out`` in what the write answers. The write empties its field
    of the row, but never the key, and the run takes the value of ``fallbacks``. A step
    that the run then skips leaves out each name, in the method ``step.<name>.left_out``.

    Beside the methods, ``declare_step`` returns four functions. ``run(values, fallbacks)``
    is what the body does for the step: it calls the methods, and the instruction between
    them, and answers what ``write`` answers, or None for a skipped step.
    ``get_skip_reason(given)`` says why ``needs``, ``when`` or ``actor`` skip the step, and
    gives None for a step that runs. ``shape(given)`` is what ``read`` gives of
    the row and the values for a step that runs. ``try_answer(given)`` is what
    ``try_step`` gives for it. An ``ask`` step has no ``try_answer``, and the body asks
    the person itself. Its ``run(approval, edits)`` saves the approval of a step with
    ``approves`` and ``edits``, each text that the person changed in the question. A step
    with no ``approves`` has no ``run``."""
    attribute = f"step.{workflow_step.name}"
    # The types of the values that an ``ask`` step shows, and of the fields of each table
    # of rows among them.
    asked_types = set()
    for _, asked_value in asked_values:
        asked_record = records.get(asked_value.type)
        asked_fields = asked_record.stored_fields if asked_record else asked_value.fields
        asked_types |= {asked_value.type, *(field.type for field in asked_fields)}
    templates = {}
    filled_types = {}
    # An ``ask`` step prints nothing. Its answer is each text that the person changed.
    printed_types = {
        name: (python_types.value_type(field, records), None)
        for name, field in editable_fields.items()
    }
    file_outputs = set()
    # The outputs with ``many`` of the Workflow file of a ``forEach`` step, each with
    # whether it is optional. The step joins the lists of the called workflows into
    # one list.
    joined_outputs = {}
    # The file that ``uses`` names. The step gives it its inputs.
    used = step_file or workflow_file
    for_each = workflow_step.for_each
    if for_each:
        [(item_name, expression)] = for_each.items()
    if used:
        input_types = {}
        for entry in used.inputs:
            if entry.name in for_each:
                continue
            input_type = python_types.value_type(entry, {})
            if entry.is_required and "default" not in entry.model_fields_set:
                input_types[entry.name] = (input_type, ...)
            else:
                input_types[entry.name] = (input_type | None, entry.default)
        inputs_model = python_types.create_model(
            f"{workflow_step.name}_inputs", input_types, schemas.ManifestInput
        )
    for output in outputs:
        declaration = spec.find_declaration(output, givers)
        if for_each and declaration.many:
            # 'maxItems' limits the list of one called workflow, not the joined list.
            declaration = declaration.model_copy(update={"max_items": None})
            joined_outputs[output.name] = output.optional
        python_type = python_types.value_type(declaration, records, is_answer=True, is_partial=True)
        if output.optional:
            python_type = python_type | None
        if for_each and not declaration.many:
            python_type = list[python_type]
        typed = (python_type, None if output.optional and not for_each else ...)
        if declaration.type == "file":
            file_outputs.add(output.name)
        if output.value:
            templates[output.name] = (output.value, declaration)
            filled_types[output.name] = typed
        else:
            printed_types[output.name] = typed
    filled_model = python_types.create_model(
        f"{workflow_step.name}_values", filled_types, ManifestOutput
    )
    printed_model = python_types.create_model(
        f"{workflow_step.name}_answer", printed_types, ManifestOutput
    )
    column_names = {field.name for field in columns}
    link_names = set(link_keys)
    actor = workflow_step.actor
    # The check lets ``access`` name only a service whose sign-in one value holds, or
    # each service that people sign in to for a step with an ``actor``. GitHub is the
    # exception: the repository of the workflow gives the box its token.
    if step_file:
        # The sign-in of a Step file is in one of its own inputs.
        holders = {entry.name: entry.type for entry in step_file.inputs}
    asked = {entry.partition(".")[0] for entry in holder.access}
    sign_ins = {name: slug for name, slug in holders.items() if slug in asked}
    lists = {
        field.name: field
        for field in (record.fields if record else [])
        if field.many and field.type in records
    }
    if workflow_step.remove:
        listed = records[lists[workflow_step.remove].type]
        key_name = listed.key_field.name
    file_needs = []
    for need in workflow_step.needs:
        field = spec.find_field(record, records, need.split("."))
        if field and field.type == "file":
            file_needs.append(need.split("."))

    def get_grants(given: dict, acting: dict | None) -> dict:
        """What the step can use: its ``secrets`` and its ``access`` by name, and as
        ``sign_ins`` the id of the sign-in that it acts with at each service, by the slug of
        the service. They are those of the user of ``actor``, whose ``username`` it gives, or
        else those that the row or the inputs of ``given`` hold."""
        username = ""
        if actor:
            username = acting["username"]
            held = acting["sign_ins"]
        else:
            # A Step file and a workflow on a sign-in read no record, and their input holds
            # the sign-in.
            values = given["record"] or given["workflow"]
            held = {slug: values[name] for name, slug in sign_ins.items()}
        return {
            "secrets": holder.secrets,
            "access": holder.access,
            "sign_ins": held,
            "username": username,
        }

    async def read_github_token(self: Workflow, sign_in_id: str, access: str) -> SandboxSecret:
        return await get_github_token(sign_in_id, access)

    async def read_given(self: Workflow, values: dict) -> dict:
        given = {"record": None, "workflow": values, "now": TemplateTime.now(UTC)}
        if record:
            async with step_session() as session:
                row = await self.subject
                given["record"] = await read_record(
                    session, sys.modules[type(self).__module__], record, records, row.id
                )
        return given

    async def get_announcement(self: Workflow, values: dict) -> str:
        given = await read_given(self, values)
        template = get_template_from_text(workflow_step.announce)
        try:
            return await template.render_async(**given)
        except constants.TEMPLATE_ERRORS as error:
            # The step did its work, so a sentence that Druks cannot fill stops nothing.
            logger.warning(
                "The step '%s' of the workflow '%s' cannot fill 'announce': %s. Correct the "
                "template.",
                workflow_step.name,
                self.kind,
                error,
            )
            return workflow_step.get_label()

    async def read(
        self: Workflow, values: dict, acting: dict | None = None, *, is_first_try: bool = True
    ) -> dict | None:
        given = await read_given(self, values)
        if not (is_first_try and await get_skip_reason(given)):
            return await shape(self, given, acting)

    async def read_asked(self: Workflow, values: dict) -> dict | None:
        given = await read(self, values)
        if given:
            # The names of an install can change while the run waits for its answer, so the
            # checkpoint keeps the names that the question shows.
            services = registry.service_registry.list_granted_account_services()
            async with step_session():
                given["accounts"] = {
                    slug: await services[slug].list_granted_accounts()
                    for slug in sorted(asked_types & set(services))
                }
        return given

    async def is_true(key: str, text: str, given: dict) -> bool:
        template = get_template_from_text(text, is_typed=True)
        try:
            value = await template.render_async(**given)
            return pydantic.TypeAdapter(bool).validate_python(value)
        except constants.TEMPLATE_ERRORS as error:
            raise FatalError(
                f"The step '{workflow_step.name}' cannot read '{key}' as a boolean: {error}. "
                "Write a template that gives true or false."
            ) from error

    async def get_skip_reason(given: dict) -> str | None:
        for need in workflow_step.needs:
            # Each run has the facts that Druks gives, so a need that names one is never
            # empty.
            if need.split(".")[0] not in constants.FACTS and actions.is_empty_need(
                read_value(need, given, link_names)
            ):
                return f"one of its needs is empty: {', '.join(workflow_step.needs)}"
        if workflow_step.when and not await is_true("when", workflow_step.when, given):
            return "'when' is false"
        # A step acts as nobody when its ``actor`` names no user.
        if actor and not read_value(actor, given, link_names):
            return "'actor' names no user"

    async def list_rows_to_remove(given: dict) -> list[dict]:
        where = workflow_step.where
        # A sample can leave the list out.
        rows = given["record"].get(workflow_step.remove) or []
        return [row for row in rows if await is_true("where", where, given | {"row": row})]

    async def read_actor(self: Workflow, values: dict) -> dict | None:
        given = await read_given(self, values)
        if not await get_skip_reason(given):
            username = read_value(actor, given, link_names)
            if current_replay.get():
                return {"username": username}
            async with step_session() as session:
                return await find_user_sign_ins(
                    session,
                    self,
                    workflow_step.name,
                    actor=actor,
                    access=holder.access,
                    username=username,
                )

    def run_as_user(run: Callable) -> Callable:
        async def wait_and_run(self: Workflow, values: dict, fallbacks: dict) -> dict | None:
            while True:
                acting = await getattr(self, f"{attribute}.actor")(values)
                if not acting:
                    return
                if replay := current_replay.get():
                    acting = await replay.ask_core(
                        "sign_ins",
                        attribute,
                        actor=actor,
                        access=holder.access,
                        username=acting["username"],
                    )
                if "sign_ins" in acting:
                    return await run(self, values, fallbacks, acting)
                reply = await AskReply.wait(
                    input_request={
                        "presentation": "in_app",
                        "label": workflow_step.get_label(),
                        # Run.get_ask gives the last document of the run to an ask that
                        # names none.
                        "artifact_id": None,
                        "context": [
                            ui.Markdown(acting["notice"]),
                            ui.Link(
                                "Open your sign-ins in Settings",
                                url=constants.SIGN_INS_URL.format(slug=acting["service"]),
                            ),
                        ],
                        "approver": acting["username"],
                        # ``continue_waiting_runs`` finds the run by the service.
                        "sign_in": acting["service"],
                    }
                )
                if reply.action == "stop":
                    raise StepStoppedError(reply.answered_by)

        return wait_and_run

    async def shape(self: Workflow, given: dict, acting: dict | None = None) -> dict:
        if used:
            inputs = {name: read_value(name, given, link_names) for name in input_types}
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
            facts = {name: given["workflow"][name] for name in constants.FACTS}
            given = {
                "record": None,
                "workflow": facts | checked.model_dump(mode="json"),
                "now": given["now"],
            }
        # The app server has only copies. Core checks the sign-ins when it does the operation.
        if not current_replay.get():
            # A sign-in can change while a run waits, so each step reads it again before
            # it uses it.
            await check_held_sign_ins(self, workflow_step.name, get_grants(given, acting))
        return given

    async def fill(self: Workflow, given: dict) -> list[pydantic.BaseModel]:
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        filled = {}
        for name, (template, declaration) in templates.items():
            try:
                if type(template) is list:
                    fields = {
                        field.name: field for field in records[declaration.type].stored_fields
                    }
                    value = [await fill_row(row, fields, given) for row in template]
                else:
                    value = await fill_template(template, declaration, given)
            except constants.TEMPLATE_ERRORS as error:
                raise FatalError(
                    f"{failure} did not fill its output '{name}': {error}. Correct the "
                    "'value' of the output."
                ) from error
            if has_value(value):
                filled[name] = value
        try:
            return [filled_model.model_validate(filled)] if templates else []
        except pydantic.ValidationError as error:
            raise FatalError(
                f"{failure} filled a value that does not fit its output: "
                f"{get_reasons(error)}. Correct the 'value' of the output, or its type."
            ) from error

    async def write(
        self: Workflow,
        checked_answers: list[pydantic.BaseModel],
        *,
        fallbacks: dict,
        original: dict | None = None,
        approval: dict | None = None,
    ) -> dict:
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        answer = {}
        fields = {}
        listed_rows = {}
        if approval:
            if not approval["by"]:
                raise FatalError(
                    f"{failure} has no approver. Answer the question as a signed-in user."
                )
            fields[workflow_step.approves] = approval | {"at": datetime.now(UTC).isoformat()}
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
        # The answer after a request for changes replaces the earlier one in full, and a null
        # leaves an earlier name out. False, 0 and an empty list are answers.
        # ast-grep-ignore: rule-2
        left_out = [name for name in fallbacks if answer.get(name) is None]
        answer = {name: value for name, value in answer.items() if name not in left_out}
        fields = {name: value for name, value in fields.items() if name not in left_out}
        # A row always has its key.
        fields |= {
            field.name: None for field in columns if field.name in left_out and not field.key
        }
        listed_rows |= {name: [] for name in left_out if name in lists}
        if original:
            # A link gives the key of a row, and the step read the fields of that row.
            as_read = original | {
                name: original[name][key] for name, key in link_keys.items() if original[name]
            }
            fields = {name: value for name, value in fields.items() if value != as_read[name]}
        written = []
        starts = []

        if fields or listed_rows:
            module = sys.modules[type(self).__module__]
            # One transaction, so a row that Druks refuses leaves each field and each
            # row of the step as it was.
            async with step_session() as session:
                row = await self.subject
                changed = {}

                if fields:
                    changed = await write_fields(
                        session,
                        module,
                        workflows,
                        record,
                        records,
                        row_id=row.id,
                        fields=fields,
                        failure=failure,
                    )
                    names = changed.get((record.name, row.id), set())
                    written = [name for name in fields if f"{record.name}.{name}" in names]
                for name, rows in listed_rows.items():
                    original_rows = []
                    if original:
                        original_rows = original[name]
                    counts = await save_rows(
                        session,
                        module,
                        workflows,
                        lists[name],
                        records,
                        owner=record,
                        owner_id=row.id,
                        rows=rows,
                        original=original_rows,
                        changed=changed,
                        failure=failure,
                    )
                    if any(counts.values()):
                        saved = ", ".join(
                            f"{count} {change}" for change, count in counts.items() if count
                        )
                        written.append(f"{name} ({saved})")
                starts = await list_change_starts(
                    session, module, workflows, records, changed, own=self.kind
                )
        return {"answer": answer, "left_out": left_out, "written": written, "starts": starts}

    async def remove_rows(self: Workflow, keys: list) -> dict:
        module = sys.modules[type(self).__module__]
        model = getattr(module, listed.name)
        table = model.__table__
        owner_link = table.c[record.link_column]
        written = []
        starts = []

        async with step_session() as session:
            row = await self.subject
            query = select(model).where(owner_link == row.id, table.c[key_name].in_(keys))

            if rows := (await session.scalars(query)).all():
                count = await actions.remove_rows(session, module, listed, records, rows)
                written = [f"{workflow_step.remove} ({count} removed)"]
                changed = {
                    (record.name, row.id): {record.name, f"{record.name}.{workflow_step.remove}"}
                }
                starts = await list_change_starts(
                    session, module, workflows, records, changed, own=self.kind
                )
        return {"answer": {}, "written": written, "starts": starts}

    def get_script(given: dict, acting: dict | None) -> dict:
        """What ``run_script_in_box`` takes to run the script of the step."""
        return {
            "label": workflow_step.get_label(),
            "command": [constants.COMMANDS[holder.shell or "bash"], "-c", holder.run],
            "values": {"record": given["record"], "workflow": given["workflow"]},
            "files": file_needs,
            "grants": get_grants(given, acting),
            "prints_answer": bool(printed_types),
        }

    async def get_call(given: dict, acting: dict | None, failure: str) -> dict:
        """What ``call_service`` takes to do the ``call`` of the step."""
        _, signature = find_method(workflow_step.call, failure)
        arguments = {}
        for name, value in workflow_step.arguments.items():
            annotation = signature.parameters[name].annotation
            try:
                arguments[name] = await fill_argument(value, given, annotation=annotation)
            except constants.TEMPLATE_ERRORS as error:
                raise FatalError(
                    f"{failure} did not fill its 'with': {error}. Correct 'with'."
                ) from error
            check_argument(workflow_step.call, signature, name, arguments[name], failure)
        return {
            "call": workflow_step.call,
            "arguments": arguments,
            "grants": get_grants(given, acting),
            "once": workflow_step.once,
            "stores_file": bool(file_outputs),
        }

    async def prepare(
        self: Workflow, given: dict, acting: dict | None
    ) -> tuple[list[pydantic.BaseModel], dict | None]:
        """The outputs that the step fills itself, and the script or the call that gives the
        other ones."""
        failure = f"The step '{workflow_step.name}' of the workflow '{self.kind}'"
        if workflow_step.fail:
            template = get_template_from_text(workflow_step.fail)
            try:
                reason = await template.render_async(**given)
            except constants.TEMPLATE_ERRORS as error:
                raise FatalError(
                    f"{failure} cannot fill 'fail': {error}. Correct the template."
                ) from error
            raise FatalError(reason)
        checked_answers = await fill(self, given)
        work = None
        if holder.run:
            work = get_script(given, acting)
        elif workflow_step.call:
            work = await get_call(given, acting, failure)
        return checked_answers, work

    def read_printed(
        self: Workflow, stdout: str, stderr_end: str
    ) -> tuple[pydantic.BaseModel, list[File]]:
        """What the script printed, and each new file that it names."""
        new_files = []
        try:
            printed = printed_model.model_validate_json(
                stdout, context={"workspace_files": new_files}
            )
        except pydantic.ValidationError as error:
            raise FatalError(
                f"The step '{workflow_step.name}' of the workflow '{self.kind}' printed an "
                f"answer that does not fit its outputs: {get_reasons(error)}. Print one JSON "
                "object with the outputs of the step, and write each other line to "
                f"stderr.{stderr_end}"
            ) from error
        return printed, new_files

    def read_called(self: Workflow, service_answer: dict) -> pydantic.BaseModel:
        """The outputs of the step in what the client gave."""
        if file_outputs:
            service_answer = dict.fromkeys(file_outputs, service_answer)
        values = {}
        for output in workflow_step.outputs:
            if output.value:
                continue
            source = output.source or output.name
            if source in service_answer:
                values[output.name] = service_answer[source]
            elif "." in source:
                parent, _, key = source.partition(".")
                nested = service_answer.get(parent)

                # The answer of a service is data of the service.
                # ast-grep-ignore: rule-3
                if isinstance(nested, dict) and key in nested:
                    values[output.name] = nested[key]
        try:
            return printed_model.model_validate(values)
        except pydantic.ValidationError as error:
            raise FatalError(
                f"The step '{workflow_step.name}' of the workflow '{self.kind}' called "
                f"{workflow_step.call}, and its answer does not fit the outputs of the step: "
                f"{get_reasons(error)}. Check the key and type of each output. "
                "If the answer can omit a key, set 'optional' to true for that output."
            ) from error

    async def answer(
        self: Workflow, given: dict, acting: dict | None = None
    ) -> list[pydantic.BaseModel]:
        checked_answers, work = await prepare(self, given, acting)
        if holder.run:

            async def read_answer(stdout: str, stderr_end: str) -> list[File]:
                printed, new_files = read_printed(self, stdout, stderr_end)
                checked_answers.append(printed)
                return new_files

            await run_script_in_box(self, workflow_step.name, work, read_answer)
        elif workflow_step.call:
            service_answer = await call_service(self, workflow_step.name, work)
            if service_answer and printed_types:
                checked_answers.append(read_called(self, service_answer))
        return checked_answers

    async def ask_core(self: Workflow, work: dict) -> list[dict]:
        """In the app server, let core do ``work``, the script or the call of the step. Give the
        outputs that come from it, as ``step.<name>`` gives them in web."""
        replay = current_replay.get()
        if workflow_step.call:
            service_answer = await replay.ask_core("call", attribute, **work)
            if not (service_answer and printed_types):
                return []
            checked = read_called(self, service_answer)
        else:

            async def describe() -> dict:
                question = replay.call.question
                if not question:
                    return work
                # The box of the script still runs, and core stores each new file from it.
                try:
                    _, new_files = read_printed(self, **question.output)
                except FatalError as error:
                    return {"error": dump_error(error)}
                return {"files": [file.path for file in new_files]}

            ran = await replay.ask_core("run", attribute, describe)
            if not printed_types:
                return []
            checked, new_files = read_printed(self, ran["stdout"], stderr_end="")
            for file in new_files:
                file._hydrate(SavedFile.model_validate(ran["files"][file.path]))
        return [checked.model_dump(mode="json", exclude_unset=True)]

    def restore_record(ran: dict) -> dict:
        if ran.get("record"):
            return ran | {"record": restore_times(ran["record"], record, records)}
        return ran

    # The models of what ``answer`` gives, in its order.
    answer_models = [
        *([filled_model] if templates else []),
        *([printed_model] if (holder.run or workflow_step.call) and printed_types else []),
    ]

    async def answer_step(
        self: Workflow, values: dict, acting: dict | None, *, is_first_try: bool
    ) -> Annotated[dict, pydantic.AfterValidator(restore_record)] | None:
        # The app server keeps the answer as JSON. The write compares the times of the record
        # with those of the answers, so the type of the answer makes them times again.
        if workflow_step.once and not current_replay.get():
            await check_not_called(self, workflow_step.name, workflow_step.call)

        given = await read(self, values, acting, is_first_try=is_first_try)
        if given:
            if workflow_step.remove:
                rows = await list_rows_to_remove(given)
                return {"keys": [row[key_name] for row in rows]}
            work = None
            if current_replay.get():
                answers, work = await prepare(self, given, acting)
            else:
                answers = await answer(self, given, acting)
            ran = {
                "record": given["record"],
                "answers": [
                    checked.model_dump(mode="json", exclude_unset=True) for checked in answers
                ],
            }
            # The body then asks core for the other answers.
            return ran | {"work": work} if work else ran

    async def write_answers(self: Workflow, ran: dict, values: dict, fallbacks: dict) -> dict:
        if workflow_step.remove:
            return await remove_rows(self, ran["keys"])
        checked_answers = [
            model.model_validate(dumped)
            for model, dumped in zip(answer_models, ran["answers"], strict=True)
        ]
        result = await write(self, checked_answers, fallbacks=fallbacks, original=ran["record"])

        if repeat := workflow_step.repeat:
            given = await read_given(self, values | fallbacks | result["answer"])
            result["is_ready"] = await is_true("until", repeat.until, given)
        return result

    async def write_approval(self: Workflow, approval: dict, edits: dict[str, str]) -> dict:
        checked = printed_model.model_validate(edits)
        result = await write(self, [checked], fallbacks={}, approval=approval)
        if edits:
            result["by"] = approval["by"]
        return result

    async def read_agent_answer(
        self: Workflow, given: dict, agent_answer: dict, fallbacks: dict
    ) -> list[pydantic.BaseModel]:
        """The outputs that the agent gave, and those that the step fills after it."""
        # The contract of an agent has no default, so the agent answers an optional
        # output that it leaves out with a null. False, 0 and an empty list are answers.
        # A null of a file empties the field.
        answered = {
            name: value
            for name, value in agent_answer.items()
            # ast-grep-ignore: rule-2
            if value is not None or (name in file_outputs and name not in fallbacks)
        }
        # The template of a ``value`` output reads the new answer in place of the earlier one.
        replaced = {name: value for name, value in fallbacks.items() if name in agent_answer}
        given = {**given, "workflow": given["workflow"] | replaced | answered}
        return [printed_model.model_validate(answered), *await fill(self, given)]

    async def fill_agent_answer(
        self: Workflow, given: dict, agent_answer: dict, fallbacks: dict
    ) -> list[dict]:
        """For the app server, where core checks the outputs before the write. A checkpoint
        keeps them, so the write saves what core checked."""
        checked = await read_agent_answer(self, given, agent_answer, fallbacks)
        return [each.model_dump(mode="json", exclude_unset=True) for each in checked]

    async def write_agent_answer(
        self: Workflow,
        given: dict,
        agent_answer: dict,
        fallbacks: dict,
        filled: list[dict] | None = None,
    ) -> dict:
        if filled:
            models = [printed_model, *([filled_model] if templates else [])]
            checked = [
                model.model_validate(dumped) for model, dumped in zip(models, filled, strict=True)
            ]
        else:
            checked = await read_agent_answer(self, given, agent_answer, fallbacks)
        return await write(self, checked, fallbacks=fallbacks, original=given["record"])

    async def write_left_out(self: Workflow, fallbacks: dict) -> dict:
        return await write(self, [], fallbacks=fallbacks)

    def get_agent(self: Workflow) -> druks.workflows.Instruction:
        # The instruction of a Step file has the name of the file. A Workflow file has no
        # app, and its name is its kind.
        if step_file:
            return registry.get_instruction(step_file.name)
        return registry.get_instruction(f"{self.app or self.kind}.{workflow_step.instruction}")

    async def finish_write(self: Workflow, result: dict) -> None:
        if result["written"]:
            summary = f"{workflow_step.name}: {', '.join(result['written'])}"
            if person := result.get("by"):
                summary += f" by {person}"
            await self._announce("fields.written", {"summary": summary}, is_feed_only=True)
        await start_from_run(self, result["starts"])

    async def check_in_core(self: Workflow, answers: list[dict]) -> None:
        """In the app server, let core check each user and each file that ``answers`` give a
        row. The write is a step, which cannot ask core, so the body asks before it. The
        write refuses a value that core refused, and only when it changes the row."""
        replay = current_replay.get()
        if replay and record:
            named = [
                entry
                for answer in answers
                for entry in list_users_and_files(record, records, answer)
            ]
            if named:
                values = [
                    {"type": type_, "name": name, "value": value}
                    for type_, name, value in dict.fromkeys(named)
                ]
                await replay.ask_core("values", attribute, values=values)

    async def save_answer(self: Workflow, *args) -> dict:
        result = await getattr(self, f"{attribute}.write")(*args)
        await finish_write(self, result)
        return result

    def empty_when_skipped(run: Callable) -> Callable:
        async def run_and_empty(self: Workflow, values: dict, fallbacks: dict) -> dict | None:
            result = await run(self, values, fallbacks)
            if not result and fallbacks:
                emptied = await getattr(self, f"{attribute}.left_out")(fallbacks)
                await finish_write(self, emptied)
            return result

        return run_and_empty

    async def run_script(
        self: Workflow, values: dict, fallbacks: dict, acting: dict | None = None
    ) -> dict | None:
        repeat = workflow_step.repeat
        tries = repeat.times if repeat else 1
        answer = {}

        for attempt in range(1, tries + 1):
            ran = await getattr(self, attribute)(values, acting, is_first_try=attempt == 1)

            if not ran:
                return
            if work := ran.get("work"):
                ran["answers"] += await ask_core(self, work)
            if not workflow_step.remove:
                await check_in_core(self, ran["answers"])
            result = await save_answer(self, ran, values, fallbacks)
            answer |= result["answer"]

            if not repeat or result["is_ready"]:
                return result | {"answer": answer}
            if attempt == tries:
                raise FatalError(
                    f"The step '{workflow_step.name}' did not meet its condition after "
                    f"{attempt} tries. Check '{repeat.until}'."
                )
            values = values | fallbacks | result["answer"]
            # The first try replaced the earlier answer.
            fallbacks = {}
            await self.sleep(
                repeat.every, label=f"Waiting for try {attempt + 1} of {workflow_step.name}"
            )

    async def run_agent(
        self: Workflow, values: dict, fallbacks: dict, acting: dict | None = None
    ) -> dict | None:
        given = await getattr(self, f"{attribute}.read")(values, acting)
        if given:
            # The body calls the agent between two steps, because a call inside a
            # ``@step`` does not wait for quota.
            grants = get_grants(given, acting)
            in_app_server = bool(current_replay.get())
            # GitHub can name the owner of the token. The body calls the agent, so a
            # checkpoint keeps the answer, and a replay of a step that finished asks
            # GitHub nothing.
            read_token = getattr(self, f"{attribute}.github")
            agent_answer = await get_agent(self)(
                agent_id=self.agent_id,
                step=workflow_step.name,
                secrets=() if in_app_server else await get_run_secrets(self, grants, read_token),
                agent_services=workflow_step.services,
                # Core makes the secrets for the app server.
                _grants=grants if in_app_server else None,
                **given,
            )
            filled = None
            if in_app_server:
                filled = await getattr(self, f"{attribute}.fill")(given, agent_answer, fallbacks)
                await check_in_core(self, filled)
            return await save_answer(self, given, agent_answer, fallbacks, filled)

    async def read_call(self: Workflow, values: dict) -> list[dict] | None:
        given = await read_given(self, values)
        if await get_skip_reason(given):
            return None
        if for_each:
            try:
                template = get_template_from_text(expression, is_typed=True)
                value = await template.render_async(**given)
                # A step that 'when' or 'needs' skipped gives no value at all.
                # ast-grep-ignore: rule-2 -- An empty list is a value: it starts no workflow.
                if value is None or jinja2.is_undefined(value):
                    raise FatalError(
                        f"The step '{workflow_step.name}' of the workflow '{self.kind}' has "
                        f"no list for 'forEach', because {expression} has no value. Give it "
                        "a value, or name it in the 'needs' of the step, so that the step "
                        "does not run without it."
                    )
                items = pydantic.TypeAdapter(list).validate_python(value, strict=True)
            except constants.TEMPLATE_ERRORS as error:
                reason = " ".join(str(error).splitlines())
                raise FatalError(
                    f"The step '{workflow_step.name}' of the workflow '{self.kind}' cannot "
                    f"read the '{item_name}' of 'forEach' as a list: {reason}. Write a "
                    "template that gives a list."
                ) from error
            if not items:
                return []
        shaped = await shape(self, given)
        inputs = {name: shaped["workflow"][name] for name in input_types}
        listener = registry.get_workflow(workflow_file.name)
        if for_each:
            return [
                get_listed_start(listener, None, inputs=inputs | {item_name: item}, account_id=None)
                for item in items
            ]
        start = get_listed_start(listener, None, inputs=inputs, account_id=None)
        return (await check_calls(self, [start]))["starts"]

    async def check_calls(self: Workflow, listed: list[dict]) -> dict:
        """Each start of ``listed`` after ``check_listed``, in ``starts``, and the id of
        this run in ``caller``."""
        async with step_session() as session:
            starts = [await check_listed(session, start, None) for start in listed]
        return {"caller": self.workflow_id, "starts": starts}

    async def write_called_outputs(self: Workflow, called_outputs: dict, fallbacks: dict) -> dict:
        try:
            checked = printed_model.model_validate(called_outputs)
        except pydantic.ValidationError as error:
            # A run returns only the outputs that its steps gave.
            raise FatalError(
                f"The step '{workflow_step.name}' of the workflow '{self.kind}' did not get "
                f"the outputs of the Workflow file '{workflow_file.name}': "
                f"{get_reasons(error)}. Make each of these outputs optional in the Workflow "
                "file, or give it a value in a step that neither 'needs' nor 'when' skips."
            ) from error
        return await write(self, [checked], fallbacks=fallbacks)

    async def run_called(self: Workflow, values: dict, fallbacks: dict) -> dict | None:
        replay = current_replay.get()
        if for_each and replay:
            raise FatalError(
                f"The step '{workflow_step.name}' of the workflow '{self.kind}' has "
                "'forEach', and the app server cannot do that yet. Remove 'forEach'."
            )
        listed = await getattr(self, f"{attribute}.read")(values)
        # An empty list gives an empty list for each output. A skipped step gives nothing.
        # ast-grep-ignore: rule-2
        if listed is None:
            return
        if not for_each:
            [start] = listed
            if replay and "reason" not in start:
                called_outputs = await replay.ask_core("uses", attribute, start=start)
            else:
                called_outputs = await run_workflow_file(self, workflow_step.name, start)
            await check_in_core(self, [called_outputs])
            return await save_answer(self, called_outputs, fallbacks)

        # One pass checks and starts each item that has no run. The first pass takes all
        # the items. A retry forks this run after the starts, and the fork repeats them
        # from their checkpoints. ``Run.retry`` gave a new run to each run that did not
        # finish. A start that Druks refused has no run to replace, so Druks refuses it
        # again. The checkpoint of a pass holds the id of the run that made it. So the fork
        # knows that the pass is not its own, and it makes one more pass for the refused
        # starts.
        entries = list(listed)
        pending_indexes = list(range(len(listed)))
        while pending_indexes:
            checked = await getattr(self, f"{attribute}.for_each")(
                [listed[index] for index in pending_indexes]
            )
            started_entries = await start_listed(checked["starts"], is_called=True)
            for index, entry in zip(pending_indexes, started_entries, strict=True):
                entries[index] = entry
            if checked["caller"] == self.workflow_id:
                break
            pending_indexes = [index for index in pending_indexes if "reason" in entries[index]]

        # The waits go in the order of the list, also after a failure, so the step fails
        # only after each called run has ended.
        failures = []
        results = []
        for entry in entries:
            try:
                results.append(
                    await get_called_result(self, workflow_step.name, entry, is_for_each=True)
                )
            except FatalError as error:
                failures.append(f"{item_name} {entry['inputs'][item_name]!r}: {error}")
        if failures:
            raise FatalError("\n".join(failures))
        called_outputs = {}
        for name in printed_types:
            values = [result.get(name) for result in results]
            if name in joined_outputs:
                is_optional = joined_outputs[name]
                if is_optional or None not in values:
                    values = [item for value in values for item in value or []]
                else:
                    # A called workflow did not give a list that is not optional. The
                    # save refuses the missing value, as it does with no 'forEach'.
                    values = None
            called_outputs[name] = values
        return await save_answer(self, called_outputs, fallbacks)

    async def try_called(self: Workflow, given: dict) -> dict:
        raise StepCheckError(
            f"The step '{workflow_step.name}' calls the Workflow file '{workflow_file.name}', "
            "and a check starts no workflow. Name a step of that file."
        )

    async def try_script(self: Workflow, given: dict) -> dict:
        if workflow_step.remove:
            return {"answer": {"removed": await list_rows_to_remove(given)}}
        answers = {}
        for checked in await answer(self, given):
            answers |= checked.model_dump(mode="json", exclude_unset=True)
        if repeat := workflow_step.repeat:
            given["workflow"] |= answers
            if record:
                fields = {name: value for name, value in answers.items() if name in column_names}
                given["record"] = given["record"] | fields
            await is_true("until", repeat.until, given)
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
    # person, or ``answer``, which runs a script or calls a client.
    methods = {}
    if workflow_step.announce:
        methods[f"{attribute}.announce"] = get_announcement
    if workflow_step.ask:
        methods[f"{attribute}.read"] = read_asked
        if workflow_step.approves:
            methods[f"{attribute}.write"] = write_approval
            return methods, save_answer, get_skip_reason, shape, None
        return methods, None, get_skip_reason, shape, None
    if workflow_file:
        methods |= {f"{attribute}.read": read_call, f"{attribute}.write": write_called_outputs}
        if for_each:
            methods[f"{attribute}.for_each"] = check_calls
        run, try_answer = run_called, try_called
    elif instruction or (step_file and step_file.prompt):
        methods |= {f"{attribute}.read": read, f"{attribute}.write": write_agent_answer}
        methods[f"{attribute}.fill"] = fill_agent_answer
        methods[f"{attribute}.github"] = read_github_token
        run, try_answer = run_agent, try_agent
    else:
        methods |= {attribute: answer_step, f"{attribute}.write": write_answers}
        run, try_answer = run_script, try_script
    if actor:
        methods[f"{attribute}.actor"] = read_actor
        run = run_as_user(run)
    methods[f"{attribute}.left_out"] = write_left_out
    return methods, empty_when_skipped(run), get_skip_reason, shape, try_answer


def list_users_and_files(
    record: spec.Record, records: dict[str, spec.Record], values: dict
) -> list[tuple[str, str, str]]:
    """The type, the name and the value of each ``user`` and each ``file`` field that
    ``values``, as a step answers them, give a row of ``record``, also in the rows that it
    lists. A user is a username, and a file is its id."""
    named = []
    for field in record.fields:
        value = values.get(field.name)
        if not value:
            continue
        if field.type == "user":
            named.append(("user", field.name, value))
        elif field.type == "file":
            named.append(("file", field.name, value["id"]))
        elif field.type in records and field.many:
            for row in value:
                named += list_users_and_files(records[field.type], records, row)
    return named


async def read_run_times(session: AsyncSession, run: Workflow) -> dict[str, str | None]:
    """``started_at`` and ``since`` of ``run``, as ``declare_steps`` says. In the app server,
    which has no table of the runs, core sends them with the call."""
    since = None
    if replay := current_replay.get():
        zone = replay.call.timezone
        started_at = replay.call.started_at
        if run.manifest.record:
            since = replay.call.since
    else:
        zone = ZoneInfo(run.account.local_timezone)
        stored_run = await session.get(Run, run.workflow_id)
        started_at = await stored_run.get_first_started_at()
        if run.manifest.record:
            since = await stored_run.get_since()
    return {
        "started_at": started_at.astimezone(zone).isoformat(),
        "since": since.astimezone(zone).isoformat() if since else None,
    }


def restore_times(values: dict, record: spec.Record, records: dict[str, spec.Record]) -> dict:
    """``values``, what ``read_record`` gave of a row of ``record``, after JSON made each
    time a text: each ``time`` field is a time again, also in a linked or a listed row."""
    restored = dict(values)
    for field in record.fields:
        value = values.get(field.name)
        if value and field.type == "time":
            restored[field.name] = (
                [datetime.fromisoformat(time) for time in value]
                if field.many
                else datetime.fromisoformat(value)
            )
        elif field.type in records and type(value) is list:
            listed = records[field.type]
            restored[field.name] = [restore_times(row, listed, records) for row in value]
        elif field.type in records and type(value) is dict:
            restored[field.name] = restore_times(value, records[field.type], records)
    return restored


async def get_pin(repo: str | None) -> dict | None:
    """The repository ``repo`` and the head commit of its default branch, as GitHub
    answers them now, and whether the GitHub App covers the repository. None when there
    is no repository. A repository that GitHub does not find, or that holds no commit,
    fails the run at once: a new read would find none either."""
    if repo:
        commit, covered = await read_head_commit(repo)
        return {"repo": repo, "commit": commit, "covered": covered}


async def find_agent(kind: str, slug: str, *, source: str = "") -> str:
    """The id of the saved agent ``slug``, which the workflow ``kind`` names, or which the
    input or the field that ``source`` describes names. A private agent works only for its
    owner, and a schedule or an event starts a workflow for the default account."""
    slug_place = f"the {source}" if source else "'agent'"
    source_note = f" in the {source}" if source else ""
    failure = f"The workflow '{kind}' names the agent '{slug}'{source_note}, and"
    async with step_session() as session:
        agent = await Agent.get_for_slug(session, slug)
    if not agent:
        raise FatalError(
            f"{failure} no agent has that slug. Give {slug_place} the slug of an agent, "
            "which its page in Agents shows, then start the workflow again."
        )
    if agent.is_private:
        raise FatalError(
            f"{failure} that agent is private. A workflow runs only as an agent for "
            "Everyone. Make the agent public, or name another agent, then start the "
            "workflow again."
        )
    return agent.id


async def record_agent(run: Workflow, input_lines: dict[str, str] | None) -> bool:
    """Record the agent that ``run`` works as, and say whether ``run`` got a chat of its own
    for its outputs. ``input_lines`` is what ``get_input_lines`` gives, or None for a
    workflow with no outputs. Call it in the body of ``run``."""
    # The page of an agent reads which workflows worked as the agent.
    await DBOS.set_event_async(
        AGENT_EVENT, run.agent_id, serialization_type=WorkflowSerializationFormat.PORTABLE
    )
    # The agent tells the outputs to the person of the run. A run that a chat
    # started has its conversation. The caller of a called run takes its outputs.
    # ast-grep-ignore: rule-2
    if input_lines is None or run.conversation_id or run._is_called:
        return False
    run.conversation_id = await DBOS.run_step_async(
        StepOptions(name="chat.start_workflow_conversation"),
        start_workflow_conversation,
        run.workflow_id,
        run.agent_id,
        input_lines,
    )
    return True


async def check_held_sign_ins(run: Workflow, step_name: str, grants: dict) -> None:
    """Fail the step ``step_name`` of ``run`` when it cannot use a sign-in of ``grants``, as
    ``get_grants`` of the step gives them."""
    if not grants["sign_ins"]:
        return
    # The app, or the workflow of a Workflow file, declares the service.
    declarer = registry.get_app(run.app) if run.app else type(run)
    username = grants["username"]
    async with step_session() as session:
        for slug, sign_in in grants["sign_ins"].items():
            handle = getattr(declarer, slug)
            if not await handle.service.has_sign_in(session):
                reason = NO_SIGN_IN_CLIENT.format(title=handle.service.title)
                raise FatalError(
                    f"The step '{step_name}' of the workflow '{run.kind}' did not run: {reason}"
                )
            connection = await handle.get(sign_in)
            failure = (
                f"The step '{step_name}' of the workflow '{run.kind}' did not run. The "
                f"sign-in to {slug} of {username or 'this row'}"
            )
            if not connection:
                raise FatalError(
                    f"{failure} is revoked. Connect it again in Settings, then start "
                    "the workflow again."
                )
            if username and run.app not in connection.row.apps:
                raise FatalError(
                    f"{failure} allows the app '{run.app}' no more. Allow the app "
                    "on it in Settings, then start the workflow again."
                )
            if not username and connection.account_id != run.account_id:
                raise FatalError(
                    f"{failure} belongs to another person. Only the person who "
                    "signed in runs a workflow with their sign-in."
                )
            client = handle.service.Authentication.get_client()
            missing = sorted(
                entry
                for entry in grants["access"]
                if entry.startswith(f"{slug}.")
                and not set(client.get_scopes([entry])) <= set(connection.scopes or [])
            )
            if missing:
                raise FatalError(
                    f"{failure} does not grant {', '.join(missing)}. Connect "
                    "it again in Settings, then start the workflow again."
                )


async def run_script_in_box(
    run: Workflow,
    step_name: str,
    script: dict,
    read_answer: Callable[[str, str], Awaitable[list[File]]],
) -> None:
    """Run ``script``, as ``get_script`` of the step ``step_name`` gives it, in a box of its
    own. ``read_answer`` takes what the script printed and the end of its stderr, and gives
    each new file that the answer names. Druks stores these files before the box goes."""
    failure = f"The step '{step_name}' of the workflow '{run.kind}'"
    secrets = await get_run_secrets(run, script["grants"], get_github_token)
    async with run._open_box(secrets, phase=script["label"]) as workspace:
        staged = copy.deepcopy(script["values"])
        # The files of one script are in a folder of their own.
        folder = uuid7_str()
        for path in script["files"]:
            value = staged["record"]
            for part in path:
                # A Step file reads no record, and a link can name no row.
                value = (value or {}).get(part)
            if value:
                value["path"] = await File(id=value["id"], name=value["name"]).upload(
                    workspace.host, folder
                )
        completed = await workspace.exec(
            script["command"], timeout=EXEC_TIMEOUT_SECONDS, stdin=to_json(staged).decode()
        )
        stderr = completed.stderr[-constants.STDERR_END :]
        stderr_end = f" The end of its stderr:\n{stderr}" if stderr else ""
        if completed.returncode:
            raise FatalError(f"{failure} exited with the code {completed.returncode}.{stderr_end}")
        if script["prints_answer"]:
            new_files = await read_answer(completed.stdout, stderr_end)
            if new_files:
                # A script names a file from the directory that it ran in.
                for file in new_files:
                    file.path = posixpath.join(workspace.working_directory, file.path)
                # The files are on the box, so Druks stores them before it goes.
                try:
                    async with step_session() as session:
                        await workspace.host.save_files(session, new_files, app=run.app)
                except SandboxDownloadError as error:
                    raise FatalError(
                        f"{failure} printed a file that Druks cannot store: {error}. "
                        "Print the path of a file that the script wrote in its box."
                        f"{stderr_end}"
                    ) from error


def find_method(call: str, failure: str) -> tuple[type[Service], inspect.Signature]:
    """The service of ``call``, such as ``postiz.create_post``, and the signature of the
    method of its client. The app server can ask for a call that no check read, so refuse a
    method that the client does not name in ``calls``."""
    slug, _, method = call.partition(".")
    service = registry.service_registry.get(slug)
    if not service:
        raise FatalError(f"{failure} did not run: {service_errors.ServiceDisabledError(slug)}")
    client_type = inspect.signature(service.get_client, eval_str=True).return_annotation
    # A client of a library is no ServiceClient, and it names no call.
    if method not in getattr(client_type, "calls", ()):
        raise FatalError(f"{failure} did not run: the client of '{slug}' has no call '{method}'.")
    return service, inspect.signature(getattr(client_type, method), eval_str=True)


def check_argument(call: str, signature: inspect.Signature, name: str, value, failure: str) -> None:
    """Refuse ``value`` for the argument ``name`` of ``call`` when it has another type than
    the method takes."""
    annotation = signature.parameters[name].annotation
    if annotation is inspect.Parameter.empty:
        return
    expected = annotation
    if is_file_argument(signature, name):
        expected = StoredFile if annotation is File else StoredFile | None
    try:
        pydantic.TypeAdapter(expected).validate_python(value, strict=True)
    except pydantic.ValidationError as error:
        raise FatalError(
            f"{failure} gave {value!r} for '{name}'. {call} takes "
            f"{inspect.formatannotation(annotation)} for this argument. Correct 'with'."
        ) from error


def is_file_argument(signature: inspect.Signature, name: str) -> bool:
    return signature.parameters[name].annotation in (File, File | None)


def get_unanswered_error(
    run: Workflow, step_name: str, call: str, title: str, error: Exception | None = None
) -> FatalError:
    # A transport error can include the credential in a header.
    cause = f": {type(error).__name__}" if error else ""
    return FatalError(
        f"The step '{step_name}' of the workflow '{run.kind}' called "
        f"{call}, and Druks got no answer of {title} that it could read{cause}. "
        f"{title} may have done what the step asked. Look in {title} before you start the "
        "workflow again, because it repeats the call."
    )


async def check_not_called(run: Workflow, step_name: str, call: str) -> None:
    """Fail a step with ``once`` whose call started before, and gave no answer that Druks
    saved."""
    title = await DBOS.get_event_async(
        run.workflow_id, f"step.{step_name}.started", timeout_seconds=0
    )
    if title:
        raise get_unanswered_error(run, step_name, call, title)


async def call_service(run: Workflow, step_name: str, work: dict) -> dict | None:
    """Do ``work``, the ``call`` of the step ``step_name``, as ``get_call`` of the step gives
    it, and return the answer of the client. A file that the client gives is stored, and the
    answer is its facts. None for a method that gives nothing."""
    failure = f"The step '{step_name}' of the workflow '{run.kind}'"
    call = work["call"]
    service, signature = find_method(call, failure)
    slug, _, method = call.partition(".")
    arguments = dict(work["arguments"])
    try:
        async with step_session() as session:
            for name, value in arguments.items():
                if value and is_file_argument(signature, name):
                    arguments[name] = await actions.get_file(
                        session, registry.get_app(run.app), name, value["id"]
                    )
            if slug in work["grants"]["sign_ins"]:
                # ``check_held_sign_ins`` checked the sign-in in this checkpoint.
                connection = await Connection.get_or_none(work["grants"]["sign_ins"][slug])
                client = await service.get_client(connection)
            else:
                client = await service.get_client()
    except HTTPException as error:
        raise FatalError(f"{failure} did not run. {error.detail}") from error
    except (
        service_errors.ServiceNotConnectedError,
        service_errors.OauthRefreshError,
    ) as error:
        raise FatalError(f"{failure} did not run: {error}") from error
    called = f"{failure} called {call}"

    if work["once"] and DBOS.workflow_id:
        await DBOS.set_event_async(f"step.{step_name}.started", service.title)
    try:
        service_answer = await getattr(client, method)(**arguments)
        if work["stores_file"] and service_answer:
            file = service_answer

            async with step_session() as session:
                if file.id:
                    file = await actions.get_file(
                        session, registry.get_app(run.app), method, file.id
                    )
                else:
                    file.name = posixpath.basename(file.name)
                    await file.save(app=run.app)
            service_answer = StoredFile.model_validate(file).model_dump()
    except FileError as error:
        raise FatalError(f"{called}. {error}") from error
    except client.error as error:
        raise FatalError(f"{called}, and {service.title} refused it: {error}") from error
    except Exception as error:
        raise get_unanswered_error(run, step_name, call, service.title, error) from error
    if signature.return_annotation in (None, NoneType):
        return
    if not service_answer:
        given_arguments = to_json(arguments, fallback=str).decode()
        raise FatalError(
            f"{called} with {given_arguments}, and {service.title} "
            "has nothing for it, for example because a person deleted it."
        )
    return service_answer


async def run_workflow_file(run: Workflow, step_name: str, start: dict) -> dict:
    """Start ``start``, the Workflow file that the step ``step_name`` of ``run`` uses, and
    wait for its outputs. Call it in the body of ``run``."""
    [started] = await start_listed([start], is_called=True)
    return await get_called_result(run, step_name, started)


async def get_called_result(
    run: Workflow, step_name: str, started: dict, *, is_for_each: bool = False
) -> dict:
    """The outputs of ``started``, a start that ``start_listed`` gave for the step
    ``step_name`` of ``run``. ``is_for_each`` says that the step waits for other runs too."""
    failure = f"The step '{step_name}' of the workflow '{run.kind}'"
    called_run = f"the workflow '{started['workflow']}'"
    if "reason" in started:
        raise FatalError(f"{failure} did not start {called_run}: {started['reason']}")
    # A wait through a handle records the called run, so that a retry goes back
    # to the start of that run and starts it again.
    called = await DBOS.retrieve_workflow_async(started["run"], existing_workflow=False)
    try:
        return await called.get_result()
    except dbos_error.DBOSUnexpectedStepError as error:
        # The run records a mismatch of the called run. A task records the mismatch of
        # this run.
        if not is_for_each or error.inputs[0] == run.workflow_id:
            raise
        raise FatalError(f"{failure} met a changed step in {called_run}. {error}") from error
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


async def check_step(
    manifests: dict[Path, spec.Manifest], name: str, sample: dict, username: str
) -> dict:
    """Run the step ``name``, ``<workflow>.<step>``, of a workflow of ``manifests``, the
    files that ``druks check manifest --step`` checked, on ``sample`` as the person
    ``username``, and return what ``try_step`` gives. The process has loaded the
    installation with these files. ``StepCheckError`` when the files have no such step,
    when the step is an ``ask`` step, or when the install has no such person."""
    workflows = {}
    for manifest in manifests.values():
        if manifest.kind == "App":
            workflows |= {
                workflow.name: (f"{manifest.name}.{workflow.name}", workflow)
                for workflow in manifest.workflows
            }
        elif manifest.kind == "Workflow":
            workflows[manifest.name] = (manifest.name, manifest)
    names = [
        f"{workflow_name}.{workflow_step.name}"
        for workflow_name, (_, workflow) in workflows.items()
        for workflow_step in workflow.steps
    ]
    if name not in names:
        raise StepCheckError(
            f"'{name}' names no step of the files. Name one of these steps: "
            f"{', '.join(names) or 'none'}."
        )
    workflow_name, _, step_name = name.partition(".")
    kind, workflow = workflows[workflow_name]
    workflow_step = next(entry for entry in workflow.steps if entry.name == step_name)
    if workflow_step.ask:
        raise StepCheckError(
            f"The step '{name}' asks a person, and nobody answers it at a command line. "
            "Name a step with 'run', 'instruction', 'uses' or 'call'."
        )
    if workflow_step.actor:
        raise StepCheckError(
            f"The step '{name}' acts as a user, and a check holds the sign-in of no other "
            "person. Name a step with no 'actor'."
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
        async with autocommit_session():
            return await instance.try_step(step_name, sample)
    finally:
        druks.workflows.current_workflow.reset(token)


async def find_user_sign_ins(
    session: AsyncSession,
    run: Workflow,
    step_name: str,
    *,
    actor: str,
    access: list[str],
    username: str,
) -> dict:
    """The sign-ins that the step ``step_name`` of ``run`` acts with as the user
    ``username``, whom the value ``actor`` names: for each service of ``access``, the one
    sign-in of that user on which the user allows the app of the run. Druks takes no other
    sign-in. Give the
    username as the account spells it, and the id of each sign-in by the slug of its
    service as ``sign_ins``.

    When the user allows the app on no sign-in to a service, give that service as
    ``service`` and what the user must do as ``notice``, in place of ``sign_ins``.

    ``FatalError`` when no user has the username, when the user cannot use the app, when
    the user allows the app on more than one sign-in to a service, and when the user
    revoked the sign-in that allows the app after the run started."""
    failure = f"The step '{step_name}' of the workflow '{run.kind}' did not run"
    app = registry.get_app(run.app)
    try:
        account = await actions.get_user(session, app, actor, username)
    except HTTPException as error:
        raise FatalError(f"{failure}: {error.detail}") from error
    sign_ins = {}
    owned = await VaultSecret.list_owned_by(session, account.id)
    started_at = (await session.get(Run, run.workflow_id)).created_at
    for slug in sorted({entry.partition(".")[0] for entry in access}):
        service = getattr(app, slug).service
        if not await service.has_sign_in(session):
            reason = NO_SIGN_IN_CLIENT.format(title=service.title)
            raise FatalError(f"{failure}: {reason}")
        connections = [
            Connection(service, row) for row in owned if row.audience == Audience.service(slug)
        ]
        # A revoked sign-in keeps its list of apps.
        allowed = [connection for connection in connections if app.name in connection.row.apps]
        live = [connection for connection in allowed if connection.row.is_live]
        if len(live) > 1:
            logins = " and ".join(sorted(str(connection) for connection in live))
            raise FatalError(
                f"{failure}. {account.username} allows the app '{app.name}' on more than one "
                f"sign-in to {service.title}: {logins}. Allow the app on one of them in "
                "Settings, then start the workflow again."
            )
        # A sign-in that was revoked before the run started is no sign-in, and the run
        # waits for a new one.
        if any(connection.row.revoked_at > started_at for connection in allowed if not live):
            raise FatalError(
                f"{failure}. The sign-in to {slug} of {account.username} is revoked. Connect "
                "it again in Settings, then start the workflow again."
            )
        if not live:
            if any(connection.row.is_live for connection in connections):
                fix = (
                    f"none of your sign-ins to {service.title} allows the app '{app.name}'. "
                    "Allow the app on one of them in Settings."
                )
            else:
                fix = (
                    f"you have no sign-in to {service.title}. Connect one in Settings, and "
                    f"allow the app '{app.name}' on it."
                )
            return {
                "username": account.username,
                "service": slug,
                "notice": (
                    f"The step '{step_name}' of the workflow '{run.kind}' acts as "
                    f"you, and {fix} The workflow goes on when you allow the app."
                ),
            }
        sign_ins[slug] = live[0].id
    return {"username": account.username, "sign_ins": sign_ins}


async def continue_waiting_runs(name: str, /, **published) -> None:
    """Continue each run that waits at a step with an ``actor`` for the person of
    ``oauth.apps_changed`` to let its app run on a sign-in to the service of the event,
    when the sign-in now lists that app. The run then reads the sign-ins again, as when
    the person answers its question with Continue."""
    async with bound_session() as session:
        account = await session.get(Account, published["account_id"])
        runs = await session.scalars(
            select(Run).where(
                Run.state == RunState.PARKED.value,
                Run.input_gate == AskReply.name,
                Run.input_request["approver"].as_string() == account.username,
                Run.input_request["sign_in"].as_string() == published["provider"],
            )
        )
        for run in runs:
            if run.workflow and run.app in published["apps"]:
                # A round that the person answered at the same moment goes on already.
                await run.resume(action="continue", answered_by=account.username)


def get_input_lines(inputs: list[spec.Field], values: dict) -> dict[str, str]:
    """The value of each of ``inputs`` that fits on one line, as Markdown that shows it word
    for word, by the label of the input. A web address is a link to itself. A yes or no
    reads "Yes" or "No", as in a question. The value of a file, of a sign-in or of an
    account of an install is an id, which names nothing to a person, so it is none of them."""
    ids = {"file"} | {service.slug for service in registry.service_registry.declared()}
    lines = {}
    for entry in inputs:
        value = values[entry.name]
        if entry.type not in ids and type(value) in (str, int, float, bool):
            line = str(value)
            if entry.type == "boolean":
                line = "Yes" if value else "No"
            if line and "\n" not in line and len(line) <= constants.LINE_LENGTH:
                shown = pages.escape_markdown(line)
                if constants.WEB_ADDRESS.fullmatch(line):
                    shown = f"[{shown}]({line})"
                lines[entry.get_label()] = shown
    return lines


async def report_steps(
    run: Workflow, steps: list[spec.WorkflowStep], statuses: dict[str, ui.StatusValue]
) -> None:
    """Show ``steps`` as the status of ``run``. ``statuses`` gives the status of each step
    that ``run`` began, by its name."""
    not_reached = ui.StatusValue("not reached")
    shown = [
        ui.ProgressStep(label=step.get_label(), status=statuses.get(step.name, not_reached))
        for step in steps
    ]
    await run.report([ui.Progress("Steps", steps=shown)])


async def announce_stop(run: Workflow, step_name: str, answered_by: str) -> None:
    """Record on the feed of ``run`` that a person stopped it at the step ``step_name``.
    ``answered_by`` is the username of that person, or empty."""
    person = f" by {answered_by}" if answered_by else ""
    await run._announce(
        "run.stopped", {"summary": f"{step_name}: stopped{person}"}, is_feed_only=True
    )


async def announce_request_for_changes(
    run: Workflow, step_name: str, answered_by: str, note: str
) -> None:
    """Record on the feed of ``run`` that a person asked for changes at the step
    ``step_name``, with ``note``. ``answered_by`` is the username of that person, or empty."""
    person = f" by {answered_by}" if answered_by else ""
    await run._announce(
        "changes.requested",
        {"summary": f"{step_name}: changes requested{person}: {note}"},
        is_feed_only=True,
    )


async def get_run_secrets(
    run: Workflow, grants: dict, read_token: Callable[[str, str], Awaitable[SandboxSecret]]
) -> tuple[ServiceField | SandboxSecret, ...]:
    """What the box of a step of ``run`` gets from ``grants``, as ``get_box_secrets`` gives
    it, and the GitHub token of the step. A workflow in a repository tells its workspace the
    level and the sign-in of the step, and the workspace gives the token. A workflow with no
    repository gets the token of the sign-in from ``read_token``."""
    held = dict(grants["sign_ins"])
    sign_in = held.pop(Github.slug, None)
    access = "write" if f"{Github.slug}.write" in grants["access"] else "read"
    secrets = await get_box_secrets(grants | {"sign_ins": held})
    if run.workspace_class is PinnedWorkspace:
        run.github_access = access
        run.github_sign_in = sign_in
    elif sign_in:
        secrets += (await read_token(sign_in, access),)
    return secrets


async def get_github_token(sign_in_id: str, access: str) -> SandboxSecret:
    try:
        return await Github.get_sandbox_secret(access=access, sign_in_id=sign_in_id)
    except GitHubOwnerUnknownError as error:
        raise FatalError(str(error)) from error


async def get_box_secrets(grants: dict) -> tuple[ServiceField | SandboxSecret, ...]:
    """What the box of a step gets from ``grants``, as ``get_grants`` of the step gives them:
    each name of ``secrets``, and the sign-in to each service of ``access``. A name such as
    ``cloudflare.api_token`` is that field of the card of the service.
    ``slack.access_token`` is the token of the app that the service installed. ``sign_ins``
    gives the id of the sign-in to each service, by its slug: the box gets that sign-in
    under the slug of the service, as chat gives a sign-in, with a token for the scopes that
    ``access`` names. ``ServiceDisabledError`` when druks.toml turns the service off, and
    ``ServiceNotConnectedError`` when the service has no installed app."""
    secrets = []
    for name in grants["secrets"]:
        slug, _, field = name.partition(".")
        service = registry.service_registry.get(slug)
        if not service:
            raise service_errors.ServiceDisabledError(slug)
        if field in vars(service.fields):
            secrets.append(getattr(service.fields, field))
        else:
            # The check lets a name that is no field of the card name only this token.
            async with step_session():
                grant = await service.get_grant()
                if not grant:
                    raise service_errors.ServiceNotConnectedError(slug)
                host = await service.get_host()
            secrets.append(SandboxSecret(name=f"{slug}_{field}", secret_id=grant.id, host=host))
    for slug, sign_in in grants["sign_ins"].items():
        service = registry.service_registry.get(slug)
        if not service:
            raise service_errors.ServiceDisabledError(slug)
        async with step_session():
            host = await service.get_host()
        secrets.append(
            SandboxSecret(
                name=slug,
                secret_id=sign_in,
                resources=service.Authentication.get_client().get_scopes(
                    entry for entry in grants["access"] if entry.startswith(f"{slug}.")
                ),
                host=host,
            )
        )
    return tuple(secrets)


def has_value(value) -> bool:
    """A missing value, a null and an empty text fill no output or field."""
    return not jinja2.is_undefined(value) and value not in (None, "")


async def fill_template(text: str, entry: spec.Field | spec.Value, given: dict):
    """Fill a template with the type of the field, input or output that takes it."""
    is_typed = bool(entry.many or entry.fields or entry.type in constants.TYPED)
    # The environment of the templates holds the apps of the installation, so Druks
    # makes the template at each fill, after every app is loaded.
    template = get_template_from_text(text, is_typed=is_typed)
    return await template.render_async(**given)


async def fill_row(row: spec.RowValue, fields: dict[str, spec.Field], given: dict) -> dict:
    """Fill one row of a listed record. Leave out each field that its template does not fill."""
    filled = {}

    for name, value in row.items():
        if type(value) is str:
            value = await fill_template(value, fields[name], given)
        if has_value(value):
            filled[name] = value
    return filled


async def fill_argument(value, given: dict, *, annotation=inspect.Parameter.empty):
    """Fill one argument of ``with``. Only the whole argument has the annotation of the
    client. A template inside a list or an object always gives text."""
    match value:
        case str():
            is_typed = annotation not in (inspect.Parameter.empty, str, str | None)
            return await get_template_from_text(value, is_typed=is_typed).render_async(**given)
        case dict():
            return {name: await fill_argument(inner, given) for name, inner in value.items()}
        case list():
            return [await fill_argument(inner, given) for inner in value]
    return value


def read_value(name: str, given: dict, link_names: set[str]):
    """The value that ``name`` of a ``needs`` or an ``ask`` names in ``given``, what a
    step read. It is a value of the run, or else, when the run has none, a field of the
    record, also through one link, such as ``product.profile``."""
    path = name.split(".")
    values = given["workflow"]
    # An optional input that the start left out is None in the run, and a name can be a
    # field of the record that is no value of the run. A link input holds the key of a
    # row, so a name through a link reads the record.
    is_through_link = len(path) > 1 and path[0] in link_names
    # ast-grep-ignore: rule-2
    is_in_run = values.get(path[0]) is not None and not is_through_link
    value = values if is_in_run else given["record"]
    for part in path:
        value = value.get(part) if type(value) is dict else None
    return value


def get_asked(
    asked: list[tuple[str, spec.Entry]],
    shown: dict,
    records: dict[str, spec.Record],
    accounts: dict[str, dict[str, str]],
) -> tuple[list[str], list[ui.Block]]:
    """The questions and the context of an ``ask`` step, from ``shown``, what the step
    read. ``asked`` holds each name of ``ask`` with the part that gives its type.
    ``accounts`` holds the names of the accounts of each service that lists accounts, by
    the slug of the service: a value typed with one shows the name of its account. Each
    item of a ``many`` text is one question. Each other value is one block of the
    context, by its type: a ``markdown`` is a ``ui.Markdown``, a ``text`` is a
    ``ui.Text``, a ``file`` is what ``pages.get_file_block`` gives, and rows are a
    ``ui.Table`` of plain fields. A title field comes first and replaces the key.
    The step shows other values that it approves as text with the field label.
    An empty value gives nothing."""
    questions = []
    blocks = []
    for name, declaration in asked:
        value = shown[name]
        if is_empty(value):
            continue
        form = spec.get_asked_form(declaration, records)
        if form == "questions":
            # A ``forEach`` step gives null for a call that left the output out.
            questions += [question for question in value if question]
        elif form == "markdown":
            blocks.append(ui.Markdown(value))
        elif form == "text":
            blocks.append(ui.Text(value))
        elif form == "file":
            blocks.append(pages.get_file_block(ui.FileSummary.model_validate(value)))
        elif form == "rows":
            listed = records.get(declaration.type)
            fields = [
                field
                for field in (listed.stored_fields if listed else declaration.fields)
                if not field.many and field.type not in records
            ]
            if listed and (title := listed.title_field):
                fields = [title, *(field for field in fields if not field.key and not field.title)]
                if key := listed.key_field:
                    value = [
                        {**row, title.name: row.get(title.name) or str(row[key.name])}
                        for row in value
                    ]
            table_rows = []
            for row in value:
                cells = []
                for field in fields:
                    cell = row.get(field.name)
                    # False and 0 are values.
                    # ast-grep-ignore: rule-2
                    if cell is None:
                        cells.append("")
                    elif field.type in accounts:
                        cells.append(pages.get_account_names(accounts[field.type], field, cell))
                    else:
                        cells.append(str(cell))
                table_rows.append(ui.TableRow(cells))
            columns = [ui.TableColumn(field.get_label()) for field in fields]
            blocks.append(ui.Table(columns=columns, rows=table_rows))
        else:
            if declaration.type in accounts:
                text = pages.get_account_names(accounts[declaration.type], declaration, value)
            elif declaration.many:
                text = to_json(value).decode()
            elif declaration.type == "boolean":
                text = "Yes" if value else "No"
            else:
                text = str(value)
            blocks.append(ui.Text(f"{declaration.get_label()}: {text}"))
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
    row: models.StoredSubject | EventSignIn | None,
    *,
    inputs: dict,
    account_id: str | None,
) -> dict:
    """One start of ``listener``, the workflow of a file, on ``row``, a row or a
    sign-in, or on no row, as plain JSON: a step returns it, and ``start_listed`` starts
    it. It holds the id and the key of the row, so the start reads no row.
    ``account_id`` is the account of the run, or None for the account of the caller.
    ``owner`` is the only account that sees the row, if it has one. ``label`` is how a
    feed line names the start."""
    name = listener.manifest.name
    return {
        "workflow": listener.kind,
        "row": row.id if row else None,
        "key": row.key if row else None,
        "inputs": inputs,
        "account": account_id,
        "owner": row.owner_id if row else None,
        "label": f"{name} on row {row.id}" if row else name,
    }


async def check_listed(
    session: AsyncSession, listed: dict, row: models.StoredSubject | EventSignIn | None
) -> dict:
    """``listed``, a start on ``row`` from ``get_listed_start``, after
    ``actions.check_start``. A start that the check refuses holds why as ``reason``,
    and ``start_listed`` does not start it."""
    listener = registry.get_workflow(listed["workflow"])
    try:
        inputs = await actions.check_start(session, listener, listed["inputs"], row, guest=None)
    except StartRefusedError as error:
        return listed | {"reason": str(error)}
    return listed | {"inputs": inputs}


async def start_listed(listed: list[dict], *, is_called: bool = False) -> list[dict]:
    """Start a run for each start of ``listed`` that holds no ``reason``. Give each start
    with the id of its run as ``run``, or with why it did not start as ``reason``: what
    it held, why Druks refused the account, or that the chain of runs is too long.
    ``is_called`` marks the starts of a ``uses`` step, which takes the outputs of each run.
    A start of the app server holds the ``run_id`` of its run.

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
            subject = {"type": listener._get_row_type(), "id": entry["row"]}
        try:
            run_id = await listener._start(
                entry["inputs"],
                subject=subject,
                subject_key=entry["key"],
                account_id=entry["account"],
                actor=entry.get("actor"),
                is_called=is_called,
                new_run_id=entry.get("run_id"),
            )
        except (PermissionDenied, FatalError) as error:
            entries.append(entry | {"reason": str(error)})
        else:
            entries.append(entry | {"run": run_id})
    return entries


async def start_from_run(run: Workflow, listed: list[dict]) -> None:
    """Start ``listed`` in the body of ``run``, as ``start_listed`` says, and record one
    feed line of ``run`` for each start that did not start."""
    for entry in await start_listed(listed):
        if "reason" in entry:
            await run._announce(
                "workflow.not_started",
                {"summary": f"{entry['label']}: {entry['reason']}"},
                is_feed_only=True,
            )


async def start_from_trigger(listed: list[dict], trigger: str) -> list[dict]:
    """Start ``listed`` for a tick, a timer or an event, as ``start_listed`` says, and
    give the starts that started. Each start that did not start gives one feed line
    ``workflow.not_started`` on its row, or with no row one log line that starts with
    ``trigger``, such as "The event site.pushed". A start on a sign-in gives the log
    line too."""
    entries = await start_listed(listed)
    refused = [entry for entry in entries if "reason" in entry]

    async def announce(session: AsyncSession) -> None:
        for entry in refused:
            line = f"{entry['label']}: {entry['reason']}"
            workflow = registry.get_workflow(entry["workflow"])
            if workflow._app_server_row:
                # The row is in the apps database, and the start holds its key.
                topic, facts = "workflow.not_started", {"summary": line}
                subject = {"type": workflow._get_row_type(), "id": entry["row"]}
                await Event.emit(
                    session,
                    type=topic,
                    subject=subject,
                    key=entry["key"],
                    facts=facts,
                    app=workflow.app,
                    row_owner=entry["owner"],
                )
                await publish(topic, subject=subject, **facts)
            elif entry["row"] and workflow.subject is not Connection:
                # A row that is gone has no feed.
                if row := await session.get(workflow.subject, entry["row"]):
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
    workflows: list[spec.AppWorkflow],
    records: dict[str, spec.Record],
    changed: dict[tuple[str, int], set[str]],
    *,
    own: str | None = None,
) -> list[dict]:
    """What the change of the rows ``changed`` starts, as ``actions.list_listeners``
    says, with no input, as the account of the caller: one start for each workflow, as
    ``start_listed`` takes it. A workflow with an empty need holds that as its
    ``reason``. The change by a step of a run lists no start of ``own``, the kind of
    that run, on any row.

    The step that made the change lists the starts in the transaction of its write. So
    when Druks stops after the write and before DBOS records the step, the step runs
    again, finds no change, and lists nothing: the change then starts no run."""
    starts, not_started = await actions.list_listeners(
        session, module, workflows, records, changed, guest=None
    )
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
    name = finished.kind.rpartition(".")[-1]
    return [
        listener
        for listener in registry.iter_workflows()
        if listener.manifest
        and name in listener.manifest.runs.on_workflow_finished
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
    workflow: the run reads such an input from the row. A ``file`` input takes the id of
    the file.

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
            for entry in manifest.inputs:
                # A run holds a file as what it is, and a start gives a file by its id.
                # The value of another workflow can have another type, which the start
                # refuses.
                if entry.type == "file" and type(given.get(entry.name)) is dict:
                    given[entry.name] = given[entry.name]["id"]
            start = get_listed_start(listener, subject, inputs=given, account_id=None)
            # The feed of the run holds the line, and the run is on that row.
            start["label"] = manifest.name
            listed.append(await check_listed(session, start, subject))
    return listed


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
    if is_dropped(published):
        return
    listed = await run_recorded(
        f"{name}.rows", lambda session: take_event(session, name, published)
    )
    await start_from_trigger(listed, f"The event {name}")


def is_dropped(published: dict) -> bool:
    """Whether the files take no event with the values ``published``."""
    return any(published.get(field) is value for field, value in constants.DROPPED_EVENTS.items())


def list_file_events(owner: type[App] | type[Workflow]) -> set[str]:
    """The events that the file of ``owner``, an app or the workflow of a Workflow file,
    names in ``onEvent`` and in ``saves``. An app with no file names none."""
    if not owner.manifest:
        return set()
    if owner.manifest.kind == "Workflow":
        return set(owner.manifest.runs.on_event)
    named = [workflow.runs.on_event for workflow in owner.manifest.workflows]
    named += [record.saves.on_event for record in owner.manifest.records if record.saves]
    return set().union(*named)


def list_sign_in_events(owner: type[App] | type[Workflow]) -> set[str]:
    """The events for which a watcher polls a sign-in that lists ``owner``, an app or the
    workflow of a Workflow file: those that a record of the app saves, and those that start
    a workflow on a sign-in."""
    if not owner.manifest:
        # The file of an owner in the app server is only there. For Python code, this is empty.
        return set(owner._app_server_sign_in_events)
    if owner.manifest.kind == "Workflow":
        return set(owner.manifest.runs.on_event) if owner.subject is Connection else set()
    taken = [
        workflow.manifest.runs.on_event
        for workflow in owner.workflows.all()
        if workflow.manifest and workflow.subject is Connection
    ]
    taken += [record.saves.on_event for record in owner.manifest.records if record.saves]
    return set().union(*taken)


async def read_sign_in(id: str, apps: list[type[App]]) -> EventSignIn | None:
    """The sign-in ``id`` for an event that ``apps`` can take. None when it is gone."""
    if connection := await Connection.get_or_none(id):
        row = connection.row
        return EventSignIn(
            id=connection.id,
            key=connection.key,
            service=connection.service.slug,
            owner_id=connection.owner_id,
            apps=row.apps,
            saves_for=[
                app.name
                for app in apps
                if row.is_live and app.name in row.apps and await row.account.can_use_app(app)
            ],
        )


async def event_matches(entry: spec.OnEvent, given: dict) -> bool:
    """Whether ``entry`` takes the event. It takes the event of a bot only with
    ``includeBots``. Then the event must meet the condition in ``when``."""
    if given["event"].get("author_is_bot") and not entry.include_bots:
        return False
    if entry.when:
        template = get_template_from_text(entry.when, is_typed=True)
        value = await template.render_async(**given)
        try:
            return pydantic.TypeAdapter(bool).validate_python(value)
        except pydantic.ValidationError as error:
            raise jinja2.TemplateRuntimeError("'when' did not give true or false.") from error
    return True


async def fill_event_values(
    entries: list[spec.Field] | list[spec.Input],
    templates: dict[str, str],
    given: dict,
) -> dict:
    """The fields or inputs that the delivery gives, by template or by name. Leave
    out a line that reads a field that the delivery lacks."""
    event = given["event"]
    values = {}
    for entry in entries:
        if entry.name in templates:
            text = templates[entry.name]

            # The check refuses a read of a field that the event does not have.
            if get_field_reads(jinja2.Environment().parse(text), "event") <= event.keys():
                values[entry.name] = await fill_template(text, entry, given)
        elif entry.type != "agent" and entry.name in event:
            values[entry.name] = event[entry.name]
    return values


async def take_event(
    session: AsyncSession,
    name: str,
    published: dict,
    *,
    owner: type[App] | type[Workflow] | None = None,
    sign_in: EventSignIn | None = None,
) -> list[dict]:
    """Save the rows of the event ``name`` with the values ``published``, and list what
    the event starts, each start as ``start_listed`` takes it. A workflow takes the
    event when it has no ``when`` or its ``when`` gives true, and the event of a bot only
    with ``includeBots``. A ``when``, an ``actor`` or a ``subject`` that fails skips the
    workflow and gives one log line.

    Each record with ``saves``, in the order of the records of its file, saves one row
    as ``save_row`` says. The event of a watcher names its sign-in in ``sign_in``. Such an
    event saves a row only for an app that the live sign-in lists and that the person who
    signed in can use. Only a workflow on a sign-in takes this event directly.
    For other events, a workflow with a record starts on
    each row whose key ``subject`` gives or, without ``subject``, whose key equals the value
    of the event with the name of the key. Druks reads the rows in the order of the ids,
    so a workflow finds the row that the same event saved. A value that does not fit the
    key names no row. Each run of ``onEvent`` waits on its row. It starts as the person
    of the delivery or, with ``actor``, one time as each person whose id ``actor`` gives,
    in the order of the list. An ``actor`` that gives no id starts nothing.

    A workflow on a sign-in takes the event of a watcher, which names its sign-in in
    ``sign_in``. It starts as the person who signed in, when the sign-in lists the app of
    the workflow, or the Workflow file. Its input typed with the service takes the
    sign-in. The run is about one item of the sign-in: its key is what ``subject`` gives,
    or else the field that the Watcher file names in ``key``, and it shows itself by the
    field that the file names in ``title``. Each run waits on its item. An event that
    names no key starts the run on the sign-in itself, and each such run waits on it.

    With ``owner``, an app or the workflow of a Workflow file, only that one takes the event.
    The app server gives it, with the ``sign_in`` of the event, which only core can read."""
    if owner:
        apps = [owner] if owner.manifest.kind == "App" else []
        listeners = owner.workflows.all() if apps else [owner]
    else:
        apps = [app for app in registry.app_registry.all() if app.manifest]
        listeners = registry.iter_workflows()
        if published.get("sign_in"):
            sign_in = await read_sign_in(published["sign_in"], apps)
    model = registry.event_registry[name]
    event = {field: value for field, value in published.items() if field in model.model_fields}
    given = {"event": event, "now": TemplateTime.now(UTC)}
    # Only a Watcher file names the key and the title of the item of its event.
    emits = None
    if not issubclass(model, WebhookEvent):
        emits = model.emits
    listed = []
    for app in apps:
        # A person lets an app save the items of a live sign-in of theirs in Settings, while
        # the person can use the app.
        if published.get("sign_in") and not (sign_in and app.name in sign_in.saves_for):
            continue
        for record in app.manifest.records:
            if record.saves and name in record.saves.on_event:
                listed += await save_row(session, app, record, name, published, sign_in, given)
    for listener in listeners:
        manifest = listener.manifest
        if not manifest or name not in manifest.runs.on_event:
            continue
        if published.get("sign_in") and listener.subject is not Connection:
            logger.warning(
                "The event %s carries a sign-in. Druks skipped %s because other people "
                "can see its runs.",
                name,
                listener.kind,
            )
            continue
        run = manifest.runs.on_event[name]
        rows = [None]
        held = {}
        if listener.subject is Connection:
            # A person lets an app or a Workflow file run on a sign-in of theirs in Settings.
            if not sign_in or (listener.app or listener.kind) not in sign_in.apps:
                continue
            rows = [sign_in]
            held = {
                entry.name: sign_in.id for entry in manifest.inputs if entry.type == sign_in.service
            }
        record = listener.records[manifest.record] if manifest.record else None
        key = record and record.key_field
        item_name = emits.key if emits and listener.subject is Connection else None
        is_item = listener.subject is Connection and bool(run.subject or item_name)
        value = None
        try:
            if not await event_matches(run, given):
                continue
            if run.actor:
                template = get_template_from_text(run.actor, is_typed=True)
                ids = await template.render_async(**given)
                if jinja2.is_undefined(ids) or is_empty(ids):
                    continue
                if type(ids) is not list:
                    ids = [ids]
                try:
                    ids = pydantic.TypeAdapter(
                        list[int | Annotated[str, pydantic.Field(min_length=1)]]
                    ).validate_python(ids, strict=True)
                except pydantic.ValidationError as error:
                    raise jinja2.TemplateRuntimeError(
                        "'actor' did not give an id or a list of ids."
                    ) from error
                actors = [str(actor) for actor in ids]
            if run.subject and key:
                value = await fill_template(run.subject, key, given)
            elif run.subject:
                # The key of an item is a text, and the key of a row has the type of its field.
                template = get_template_from_text(run.subject, is_typed=False)
                value = await template.render_async(**given)
            elif key or item_name:
                value = event.get(key.name if key else item_name)
        except constants.TEMPLATE_ERRORS as error:
            reason = " ".join(str(error).splitlines())
            logger.info("The event %s did not start %s: %s", name, manifest.name, reason)
            continue
        shown = {}
        if is_item:
            if is_empty(value):
                logger.info(
                    "The event %s did not start %s: it gives no key of an item.",
                    name,
                    manifest.name,
                )
                continue
            rows = [sign_in.get_item(str(value))]
            title = emits.title and event.get(emits.title)
            if not is_empty(title):
                shown = {"key": str(title)}
        if key:
            if is_empty(value):
                continue
            try:
                value = pydantic.TypeAdapter(
                    python_types.value_type(key, listener.records)
                ).validate_python(value)
            except pydantic.ValidationError as error:
                if run.subject:
                    logger.info(
                        "The event %s did not start %s: %s", name, manifest.name, get_reasons(error)
                    )
                continue
            table = listener.subject.__table__
            rows = (
                await session.scalars(
                    select(listener.subject).where(table.c[key.name] == value).order_by(table.c.id)
                )
            ).all()
        if not rows:
            continue
        inputs = [entry for entry in manifest.inputs if entry.name not in held]
        try:
            values = await fill_event_values(inputs, run.inputs, given)
        except constants.TEMPLATE_ERRORS as error:
            reason = " ".join(str(error).splitlines())
            for row in rows:
                start = get_listed_start(listener, row, inputs={}, account_id=None)
                listed.append(start | {"reason": reason})
            continue
        if listener.subject is Connection:
            start = await get_event_start(session, listener, values | held, rows[0])
            listed.append(start | {"account": sign_in.owner_id} | shown)
        else:
            for row in rows:
                start = await get_event_start(session, listener, values, row)
                if run.actor:
                    listed.extend(start | {"actor": actor} for actor in actors)
                else:
                    listed.append(start)
    return listed


async def get_event_start(
    session: AsyncSession,
    listener: type[Workflow],
    values: dict,
    row: models.StoredSubject | EventSignIn | None,
) -> dict:
    """The start of ``listener``, the workflow of a file, on ``row`` for an event, as
    ``check_listed`` gives it. An input that is no field of the record takes the value
    with its name when it is not empty. A start by ``onEvent`` gives the inputs that its
    templates filled. A start by ``onRecordAdd`` gives the values of the delivery."""
    manifest = listener.manifest
    fields = set()
    if manifest.record:
        fields = {field.name for field in listener.records[manifest.record].fields}
    given = {
        entry.name: found
        for entry in manifest.inputs
        if entry.name not in fields and not is_empty(found := values.get(entry.name))
    }
    start = get_listed_start(listener, row, inputs=given, account_id=None)
    return await check_listed(session, start, row)


async def save_row(
    session: AsyncSession,
    app: type[App],
    record: spec.Record,
    name: str,
    published: dict,
    sign_in: EventSignIn | None,
    given: dict,
) -> list[dict]:
    """Save one row of ``record``, a record of the App file of ``app``, from the event
    ``name`` with the values ``published``, and list what the row starts, each start as
    ``start_listed`` takes it. A false ``when`` skips the record, and so does the event
    of a bot without ``includeBots``. A template that fails or a ``when`` that gives no
    boolean skips the record and gives one log line. Each
    field without a template and named like a field of the event takes its value, read
    as the type of the field, when the delivery has it, also when it is empty. A ``many``
    field that lists a record, a ``user`` field, a ``file`` field and an approval take
    nothing. A row with the key of the event takes the values that differ. Else Druks
    adds the row, and two deliveries with one new key make one row: the second one
    updates it. When the event has a sign-in and the record has one ``user`` field,
    Druks writes the person who signed in if that field is empty.
    ``given`` is what the templates of the delivery read: ``event`` and
    ``now``.

    A new row starts each workflow that runs ``onRecordAdd`` on the record, as
    ``get_event_start`` says. A changed row starts the workflows that the change starts,
    as ``list_change_starts`` says. An empty key, a value that does not fit its field,
    and a link that names no row save nothing, start nothing and give one log line.

    Under the event, ``fields`` maps a field of the record to a template. Druks leaves
    out a line that reads a field that the delivery lacks. The map can include the key.
    With ``saves.in``, the key names a row in the list of one owner row. The event gives
    the key of the owner under the name of its key field, or ``lookup`` names a field of
    the owner and gives its value in a template. If the value is empty, or names no
    owner row or more than one, Druks saves nothing and writes one line to the log. A
    new or changed row in the list changes the owner row and starts no ``onRecordAdd``
    run. Druks checks ``onRecordChange`` for both rows together."""
    manifest = app.manifest
    records = {each.name: each for each in manifest.records}
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    table = model.__table__
    key = record.key_field
    list_name = record.saves.list_name
    owner = records[list_name.partition(".")[0]] if list_name else None
    save = record.saves.on_event[name]
    fields = [field for field in record.fields if field.takes_event_value(records)]
    try:
        if not await event_matches(save, given):
            return []
        values = await fill_event_values(fields, save.fields, given)
        # ``lookup`` names the field of the owner as ``<Record>.<field>``.
        if save.lookup:
            [(lookup_name, text)] = save.lookup.items()
            [owner_field] = [
                field for field in owner.fields if field.name == lookup_name.partition(".")[2]
            ]
            owner_value = await fill_template(text, owner_field, given)
        elif owner:
            owner_field = owner.key_field
            lookup_name = owner_field.name
            owner_value = given["event"].get(lookup_name)
    except constants.TEMPLATE_ERRORS as error:
        reason = " ".join(str(error).splitlines())
        logger.info("The event %s saved no %s: %s", name, record.name, reason)
        return []

    if is_empty(values.get(key.name)):
        logger.info("The event %s saved no %s: its key '%s' is empty.", name, record.name, key.name)
        return []
    if owner and is_empty(owner_value):
        logger.info(
            "The event %s saved no %s: the value of '%s' for the owner row is empty.",
            name,
            record.name,
            lookup_name,
        )
        return []
    types = {
        field.name: (python_types.value_type(field, records) | None, None)
        for field in fields
        if field.name in values
    }
    body_model = python_types.create_model(
        f"save_{models.snake_name(record.name)}", types, schemas.ManifestInput
    )
    links = [field for field in record.fields if field.type in records and not field.many]
    changed = {}
    try:
        values = body_model.model_validate(values).model_dump()
        await actions.check_agents(session, record, values)
        values = await actions.check_granted_accounts(record.fields, values)
        identity = {key.name: values[key.name]}

        if owner:
            value_type = pydantic.TypeAdapter(python_types.value_type(owner_field, records))
            owner_value = value_type.validate_python(owner_value)
            owner_id = await actions.get_linked_row_id(
                session, module, owner, lookup_name, owner_value, field=owner_field, guest=None
            )
            identity[owner.link_column] = owner_id
            changed[owner.name, owner_id] = {owner.name, list_name}

        columns = values | await actions.get_link_columns(
            session, module, table, links, records, values, guest=None
        )
        # A link can write the owner column too. The list determines the owner.
        columns.update(identity)
    except pydantic.ValidationError as error:
        logger.info("The event %s saved no %s: %s", name, record.name, get_reasons(error))
        return []
    except HTTPException as error:
        logger.info("The event %s saved no %s: %s", name, record.name, error.detail)
        return []
    users = [field.name for field in record.fields if field.type == "user"]
    user = users[0] if sign_in and len(users) == 1 else None

    if user:
        columns[user] = sign_in.owner_id
    row_id = await session.scalar(
        pg_insert(table).values(columns).on_conflict_do_nothing().returning(table.c.id)
    )
    if row_id:
        await actions.set_timers(
            session, module, manifest.workflows, record, row_id=row_id, values=columns
        )
        if list_name:
            changed[record.name, row_id] = actions.get_changed_names(record, columns)
            return await list_change_starts(session, module, manifest.workflows, records, changed)
        added = await session.get(model, row_id)
        return [
            await get_event_start(
                session,
                app.workflows.get(f"{app.name}.{workflow.name}"),
                await fill_event_values(workflow.inputs, {}, {"event": published}),
                added,
            )
            for workflow in manifest.workflows
            if workflow.record == record.name and workflow.runs.on_record_add
        ]
    row_id = await session.scalar(select(table.c.id).filter_by(**identity))
    if user and await session.scalar(select(table.c[user]).where(table.c.id == row_id)):
        del columns[user]
    updated = await actions.update_columns(
        session, module, manifest.workflows, record, records, row_id=row_id, columns=columns
    )
    if updated:
        return await list_change_starts(
            session, module, manifest.workflows, records, changed | updated
        )
    return []


async def list_tick_starts(
    self: Workflow, workflow: spec.AppWorkflow, records: dict[str, spec.Record]
) -> dict:
    """List one start of the workflow of ``self`` for each row of its record that a tick
    starts, in the order of the ids, with no input, as the owner of the row when the row
    belongs to one account, else as the default account. A row with an empty need gets no
    run. This is the step ``schedule.tick`` of the cron of ``workflow``. It starts
    nothing: ``run_tick`` starts each run in its body.

    With ``skipUnchanged``, a row also gets no run when nothing changed for it since the
    last finished run of the workflow on it. That run saved the value of the field that
    changes and its version. The row changed when the field holds another value, or when
    the type of the field says that the value is no longer at that version, as
    ``IS_UNCHANGED`` says. The tick asks with no transaction open. It writes nothing,
    so a step that runs again lists the same rows.

    Each row shows by its title, or by its key if the title is absent or empty.
    A row that belongs to one account shows as "row <id>". Give the
    starts, each as ``start_listed`` takes it and with how its row shows as ``name``; the
    rows not started, each with its empty needs; and the rows that did not change, each
    with the version that its last finished run saved."""
    subject = type(self).subject
    listed = await check_tick_rows(await read_tick_rows(self, workflow, records))
    row_ids = [start["row"] for start in listed["starts"]]
    async with step_session() as session:
        # A row removed since the first read is gone, and gets no run.
        kept = set(await session.scalars(select(subject.id).where(subject.id.in_(row_ids))))
    return listed | {"starts": [start for start in listed["starts"] if start["row"] in kept]}


async def read_tick_rows(
    self: Workflow, workflow: spec.AppWorkflow, records: dict[str, spec.Record]
) -> dict:
    """The part of ``list_tick_starts`` that reads the rows, which the app server runs. It
    reads no account: a start on a row with no owner has none. ``saved`` holds the value
    and the saved version of each row that may not have changed, and ``versioned_type`` the
    type of their field, for ``check_tick_rows``."""
    cls = type(self)
    module = sys.modules[cls.__module__]
    table = cls.subject.__table__
    # The check gives the record of a workflow with ``skipUnchanged`` such a field.
    versioned_field = workflow.runs.skip_unchanged and next(
        field
        for field in records[workflow.record].fields
        if field.type in python_types.IS_UNCHANGED and not field.many
    )
    # The Schedules page shows a tick to each person who can use the app. A row of a class
    # with an owner shows there by its id, not by its key, which is the login of its owner.
    # A SQL expression has no truth value.
    # ast-grep-ignore: rule-2
    is_owned = cls.subject.owner_id is not None

    def name(row) -> str:
        return f"row {row.id}" if is_owned else row.key

    not_started = []
    # The start of each row with no empty need, by the id of the row.
    starts = {}
    saved = []
    async with step_session() as session:
        rows = (await session.scalars(select(cls.subject).order_by(cls.subject.id))).all()
        for row in rows:
            needs = await actions.list_empty_needs(
                session, module, workflow, records, schemas.ManifestInput(), row, guest=None
            )
            if needs:
                not_started.append({"id": row.id, "key": name(row), "needs": needs})
            else:
                start = get_listed_start(cls, row, inputs={}, account_id=row.owner_id)
                starts[row.id] = start | {"name": name(row)}
        if versioned_field:
            query = select(table.c.id, table.c[versioned_field.name], cls.subject.versions)
            saved = [
                {"row": row_id, "value": value, "version": versions[cls.kind]["version"]}
                for row_id, value, versions in (await session.execute(query)).all()
                # Another workflow on the record saves its own version beside this one.
                if value
                and row_id in starts
                and (versions or {}).get(cls.kind, {}).get("value") == value
            ]
    return {
        "starts": list(starts.values()),
        "empty_needs": not_started,
        "saved": saved,
        "versioned_type": versioned_field.type if versioned_field else None,
    }


async def check_tick_rows(read: dict) -> dict:
    """The part of ``list_tick_starts`` that needs what only core has, for ``read``, which
    ``read_tick_rows`` gives: the default account for a start with none, and the service
    that says whether a row changed."""
    async with step_session() as session:
        default_account = await Account.get_for_run(session, account_id=None)
    starts = {
        start["row"]: start | {"account": start["account"] or default_account.id}
        for start in read["starts"]
    }
    up_to_date = []
    for saved in read["saved"]:
        is_unchanged = python_types.IS_UNCHANGED[read["versioned_type"]]
        if await is_unchanged(saved["value"], saved["version"]):
            row_id = saved["row"]
            key = starts.pop(row_id)["name"]
            up_to_date.append({"id": row_id, "key": key, "version": saved["version"]})
    return {
        "starts": list(starts.values()),
        "empty_needs": read["empty_needs"],
        "up_to_date": up_to_date,
    }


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
    }
    await DBOS.set_event_async(
        "rows", result, serialization_type=WorkflowSerializationFormat.PORTABLE
    )


async def list_timer_starts(
    self: Workflow,
    workflow: spec.AppWorkflow,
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
    row when the row belongs to one account, else as the default account, which
    ``name_accounts`` gives. A row with an empty need holds that as the ``reason`` of its
    start."""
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


async def name_accounts(starts: list[dict]) -> list[dict]:
    """``starts`` of a timer, each with the default account when it has none. The app server
    does not know the default account, so core does this after the app server lists them."""
    async with step_session() as session:
        for start in starts:
            start["account"] = (await Account.get_for_run(session, start["account"])).id
    return starts


@DBOS.workflow(name=constants.TIMER_WORKFLOW)
async def run_timer(kind: str, row_id: int, time: str, account_id: str | None) -> None:
    """The timer that ``actions.set_timers`` sets. Run the step ``schedule.time`` of the
    workflow ``kind``, and start the run that the step lists, as ``start_from_trigger``
    says. DBOS records the start as a child of the timer, so a replay starts no run
    again. A workflow that the files no longer hold, or that no longer runs on a ``time``
    field, starts nothing, and the timer finishes."""
    # The install imports the workflows, which import this module.
    from druks.app_server.install import wait_until_connected  # noqa: PLC0415

    if not registry.get_workflow(kind):
        await wait_until_connected()
    workflow = registry.get_workflow(kind)
    if workflow and hasattr(workflow, "schedule.time"):
        # A timer has no run, so the step runs on a bare instance, which holds nothing.
        listed = await getattr(workflow(), "schedule.time")(
            row_id, datetime.fromisoformat(time), account_id
        )
        await start_from_trigger(listed, f"The timer of {kind}")


async def set_held_timers(app: type[App]) -> None:
    """The ``on_startup`` of an App file: set the timers that ``list_held_timers`` lists."""
    await enqueue_held_timers(await list_held_timers(app))


async def list_held_timers(app: type[App]) -> dict[str, list[dict]]:
    """A timer for each row of ``app`` that holds a time ahead in the ``time`` field that
    the ``onSchedule`` of a workflow names, by the kind of the workflow. Each one is the
    ``row_id`` and the ``time`` that ``actions.enqueue_timer`` takes."""
    now = datetime.now(UTC)
    timers = {}
    async with step_session() as session:
        for workflow in app.workflows.all():
            if hasattr(workflow, "schedule.time"):
                table = workflow.subject.__table__
                held = table.c[workflow.manifest.runs.on_schedule]
                rows = await session.execute(select(table.c.id, held).where(held > now))
                timers[workflow.kind] = [
                    {"row_id": row_id, "time": time.astimezone(UTC).isoformat()}
                    for row_id, time in rows
                ]
    return timers


async def enqueue_held_timers(timers: dict[str, list[dict]]) -> None:
    """Set ``timers``, which ``list_held_timers`` gives, as ``actions.set_timers`` does for
    a write. A row that has its timer keeps it, with the account of its write. A timer set
    here has no account, as the row does not record who wrote the time, so
    ``list_timer_starts`` lists its run as the owner of the row, else as the default
    account. So a row that held its time before the file named the field gets its run,
    and so does each row after DBOS lost its timers."""
    async with step_session() as session:
        for kind, held in timers.items():
            for timer in held:
                await actions.enqueue_timer(session, kind, account_id=None, **timer)
            logger.info(
                "%s: %d rows hold a time ahead, and each has its timer. A timer that Druks set "
                "at its start runs as the owner of the row, else as the default account.",
                kind,
                len(held),
            )


async def write_fields(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[spec.AppWorkflow],
    record: spec.Record,
    records: dict[str, spec.Record],
    *,
    row_id: int,
    fields: dict,
    failure: str,
) -> dict[tuple[str, int], set[str]]:
    """Write ``fields`` to the row of ``record`` with the id ``row_id``, and give the rows
    that the write changed, as ``actions.update_row`` does. A value that the row refuses
    fails the run, and the reason starts with ``failure``."""
    try:
        return await actions.update_row(
            session, module, workflows, record, records, row_id=row_id, values=fields, guest=None
        )
    except HTTPException as error:
        raise FatalError(f"{failure} wrote no field: {error.detail}") from error
    except IntegrityError as error:
        raise FatalError(
            f"{failure} wrote no field, because the {record.get_label().lower()} refused the "
            f"value: {error.orig}"
        ) from error


async def save_rows(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[spec.AppWorkflow],
    field: spec.Field,
    records: dict[str, spec.Record],
    *,
    owner: spec.Record,
    owner_id: int,
    rows: list[dict],
    original: list[dict],
    changed: dict[tuple[str, int], set[str]],
    failure: str,
) -> dict:
    """Save ``rows`` as rows that the row of ``owner`` with the id ``owner_id`` lists in
    ``field``, and give how many rows each change touched, by the name of the change.
    Add each new or changed row and its owner to ``changed`` for ``onRecordChange``.

    A row whose key the owner row lists already takes each value that the new row holds,
    and keeps each field that the new row leaves out. ``original`` holds the rows as the
    step read them. A row with a key that the step read takes only the values that
    differ from what the step read, so a step that gives a whole row back does not
    write back what it read of the other fields. A row with a new key is added, and
    each other row stays. Druks does not add a row again that the step read and that is
    gone. When the listed record has no key, ``rows`` replace
    the rows of the owner row, unless they hold the same values in the same order. A
    field that an added row leaves out is empty. A row that lists rows itself saves them
    by the same rule, and a list that is null or left out changes no row. A kept row
    counts as updated when one of its values differs, or when a row that it lists
    changes, as ``actions.is_changed`` says. A link gives the
    key of a row, a ``user`` field gives a username, and a ``file`` field gives a file as
    ``actions.get_file_columns`` takes it. Druks sets the
    timers of each row that it adds or updates, as ``actions.set_timers`` says. A key
    twice in ``rows``, and a row that the record refuses, fail the run, and the reason
    starts with ``failure``."""
    listed = records[field.type]
    table = getattr(module, listed.name).__table__
    app = registry.get_app_by_module(module.__name__)
    owner_link = table.c[owner.link_column]
    key = None
    if listed.key_field:
        key = listed.key_field.name
    links = [each for each in listed.fields if each.type in records and not each.many]
    lists = [each for each in listed.fields if each.type in records and each.many]
    approvals = [each.name for each in listed.fields if each.type == "approval"]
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
        read_rows = {row[key]: row for row in original} if key else {}
        new_rows = []

        for row in rows:
            changes = row
            if key and row[key] in read_rows:
                as_read = read_rows[row[key]]
                # The step read the id of a linked row and gives its key, so a link
                # always differs.
                changes = {name: value for name, value in row.items() if value != as_read.get(name)}
            for name in approvals:
                # Only null can empty an approval. Even an empty object is a value.
                # ast-grep-ignore: rule-2
                if changes.get(name) is not None:
                    row_key = f" with the key '{row[key]}'" if key else ""
                    raise FatalError(
                        f"{failure} cannot save the row{row_key} in '{field.name}'. "
                        f"A step cannot write an approval to '{name}'. "
                        "Leave out the field or give null to empty it."
                    )
            await actions.check_agents(session, listed, changes)
            changes = await actions.check_granted_accounts(listed.fields, changes)
            new_rows.append(
                {name: value for name, value in changes.items() if name in table.c}
                | await actions.get_link_columns(
                    session, module, table, links, records, changes, guest=None
                )
                | await actions.get_user_columns(session, app, listed, changes)
                | await actions.get_file_columns(session, app, listed, changes)
                # A link to the record of the owner writes this column too, and the row
                # belongs to the row that lists it.
                | {owner_link.name: owner_id}
            )
        if key:
            by_key = {stored[key]: stored for stored in stored_rows}
            kept_rows = [by_key.get(row[key]) for row in rows]
        else:
            # An insert leaves each column that the row does not give empty.
            columns = [column.name for column in table.c if column.name not in ("id", "created_at")]
            kept_rows = [None] * len(rows)
            if len(stored_rows) == len(new_rows) and not any(
                actions.is_changed(values.get(name), stored[name])
                for stored, values in zip(stored_rows, new_rows, strict=True)
                for name in columns
            ):
                kept_rows = list(stored_rows)
            else:
                removed = await session.execute(delete(table).where(owner_link == owner_id))
                counts["removed"] = removed.rowcount
        for row, values, stored in zip(rows, new_rows, kept_rows, strict=True):
            if stored:
                row_id = stored["id"]
                differing = {
                    name: value
                    for name, value in values.items()
                    if actions.is_changed(value, stored[name])
                }
                if differing:
                    changed[listed.name, row_id] = actions.get_changed_names(
                        listed, differing, stored
                    )
                    await session.execute(
                        update(table).where(table.c.id == row_id).values(differing)
                    )
                    await actions.set_timers(
                        session, module, workflows, listed, row_id=row_id, values=differing
                    )
            elif key and row[key] in read_rows:
                # Another run removed this row after the step read it.
                continue
            else:
                row_id = await session.scalar(insert(table).values(values).returning(table.c.id))
                changed[listed.name, row_id] = actions.get_changed_names(listed, values)
                await actions.set_timers(
                    session, module, workflows, listed, row_id=row_id, values=values
                )
                counts["added"] += 1
            for each in lists:
                # An empty list is an answer: it removes the rows of a record with no key.
                # ast-grep-ignore: rule-2
                if row.get(each.name) is not None:
                    await save_rows(
                        session,
                        module,
                        workflows,
                        each,
                        records,
                        owner=listed,
                        owner_id=row_id,
                        rows=row[each.name],
                        original=[],
                        changed=changed,
                        failure=failure,
                    )
            if stored and (listed.name, row_id) in changed:
                counts["updated"] += 1
    except HTTPException as error:
        raise FatalError(f"{failure} saved no row of '{field.name}': {error.detail}") from error
    except IntegrityError as error:
        raise FatalError(
            f"{failure} saved no row of '{field.name}', because the "
            f"{listed.get_label().lower()} refused the row: {error.orig}"
        ) from error
    if any(counts.values()):
        changed.setdefault((owner.name, owner_id), {owner.name}).add(f"{owner.name}.{field.name}")
    return counts


async def read_record(
    session: AsyncSession,
    module: ModuleType,
    record: spec.Record,
    records: dict[str, spec.Record],
    row_id: int,
) -> dict:
    """The fields of the row of ``record`` with the id ``row_id``, by name. A link holds
    the fields of the linked row, and a ``many`` field that lists a record holds its
    rows. A link inside a linked or listed row holds the id of its row. A ``user`` field
    holds the username, as ``actions.select_rows`` gives it, and a ``file`` field holds
    what ``get_fields`` gives."""
    table = getattr(module, record.name).__table__
    row = (
        (await session.execute(actions.select_rows(record, table).where(table.c.id == row_id)))
        .mappings()
        .one()
    )
    values = get_fields(record, row)
    for field in record.fields:
        if field.type in records:
            linked = getattr(module, field.type).__table__
            if field.many:
                owner_link = linked.c[record.link_column]
                rows = await session.execute(
                    actions.select_rows(records[field.type], linked)
                    .where(owner_link == row_id)
                    .order_by(linked.c.id)
                )
                values[field.name] = [
                    get_fields(records[field.type], listed) for listed in rows.mappings()
                ]
            elif values[field.name]:
                linked_row = await session.execute(
                    actions.select_rows(records[field.type], linked).where(
                        linked.c.id == values[field.name]
                    )
                )
                values[field.name] = get_fields(records[field.type], linked_row.mappings().one())
    return values


def get_fields(record: spec.Record, row) -> dict:
    """The fields of ``record`` that are columns of ``row``, by name. A file gives its id,
    its name, its size and its content type. An approval gives the person and the time
    only while the row holds the values that the person saw."""
    values = {field.name: row[field.name] for field in record.fields if field.name in row}
    for field in record.fields:
        if field.type == "file" and values.get(field.name):
            values[field.name] = StoredFile.model_validate(values[field.name]).model_dump()
        elif field.type == "approval":
            values[field.name] = record.get_approval(field, row)
    return values
