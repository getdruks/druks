"""The body of a run of a workflow of a manifest file, and what starts a run on a schedule.

The first checkpoint of a run, ``<kind>.run.values``, reads the values that each step reads
as ``workflow``, so a replay reads the same values. A run of a workflow with an ``agent``
then finds that saved agent in ``<kind>.run.agent``, so a replay and a retry keep the
agent. When the workflow has outputs, and the run has no conversation and no caller, the
body then starts a chat with the agent in ``chat.start_workflow_conversation``. A run that a
schedule for a room started has its chat before the body. Before each step and after the
last one, such a run shows its steps as its status in that chat, in a checkpoint ``report``.
A run with a repository then reads the commit that it works at in ``<kind>.run.repository``.
The steps follow, as ``steps`` says. After the last one, ``<kind>.run.listeners`` lists what
the end of the run starts."""

import logging
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import ClassVar
from zoneinfo import ZoneInfo

import pydantic
from dbos import WorkflowSerializationFormat
from dbos import error as dbos_error
from pydantic_core import to_jsonable_python
from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, ui
from druks.accounts.models import Account
from druks.agents.constants import AGENT_EVENT
from druks.agents.models import Agent
from druks.apps import App
from druks.durable import Run, RunState, engine
from druks.durable.engine import step_session
from druks.durable.exceptions import FatalError
from druks.files.models import FileRecord
from druks.models import StoredSubject
from druks.prompts.resolver import TemplateTime
from druks.services.base import ScopedService
from druks.workflows import Workflow, step

from . import constants, exceptions, models, python_types, spec, steps
from .cells import escape_markdown
from .contracts import StoredFile
from .starts import Start

logger = logging.getLogger(__name__)


class ManifestWorkflow(Workflow):
    """The workflow of an App file or of a Workflow file. ``loader.declare_workflow`` makes one
    subclass for each workflow, which holds what the file says about it: ``manifest``, the
    records of the file, and the runner and the checkpoints of each step.

    The body first reads the values of the run, in one checkpoint. A workflow with an
    ``agent`` then finds the saved agent with that slug, before a box starts. Each step that
    an agent answers runs as that agent. The body then goes through the steps from the top.
    Each answer of a step stays in the run until a request for changes makes the run do the
    step again, and a later step reads it as ``workflow.<name>``.

    The first checkpoint and each step that changed the row list each run that the change
    starts, as ``list_change_starts`` says. The body then starts each one, as
    ``start_listed`` says, and the run goes on.

    The body returns the outputs of the workflow that the run wrote."""

    abstract = True
    # The records of the App file by name, and none for a Workflow file.
    records: ClassVar[dict[str, spec.Record]]
    # The parts that give a type to the values of the run, as ``ManifestSet.list_typed_values``
    # says.
    givers: ClassVar[list[spec.Entry]]
    # What runs each step, in the order of the steps, by the name of the step.
    runners: ClassVar[dict[str, steps.StepRunner]]

    def __init__(self) -> None:
        super().__init__()
        # The saved agent that answers the agent steps of the run.
        self.agent_id: str | None = None
        # What ``steps.PinnedWorkspace`` reads: the repository and the commit of the run, and
        # the level and the sign-in of the step, which the step sets before it gets a box.
        self.pin: dict | None = None
        self.github_access: str | None = None
        self.github_sign_in: str | None = None

    @classmethod
    def get_file_name(cls) -> str:
        """The name of the file that holds the workflow: its App file, or the Workflow file,
        whose workflow has no app and runs as its name. A person allows this name on a
        sign-in, and the id of each instruction of the file starts with it."""
        return cls.app or cls.kind

    @classmethod
    def get_record(cls) -> spec.Record | None:
        return cls.records[cls.manifest.record] if cls.manifest.record else None

    @classmethod
    def list_columns(cls) -> list[spec.Field]:
        """The fields of the record that its table has a column for. A workflow with no record
        has none."""
        record = cls.get_record()
        return record.list_column_fields(cls.records) if record else []

    @classmethod
    def find_repository(cls) -> tuple[str, str] | None:
        """Where the run reads its own repository: ``record`` and the name of a field, or else
        ``workflow`` and the name of an input. A list of repositories is data for the steps,
        and gives no checkout."""
        for root, entries in (("record", cls.list_columns()), ("workflow", cls.manifest.inputs)):
            for entry in entries:
                if entry.holds_one("repository"):
                    return root, entry.name

    @classmethod
    def get_service(cls, slug: str) -> ScopedService:
        """The service ``slug`` with the scopes that the steps act with, which the app
        declares, or the class of the workflow of a Workflow file. The attribute of that class
        has a dot in its name, as ``loader.declare_workflow_file`` writes it, so no service
        takes the place of a method."""
        if cls.app:
            return getattr(registry.get_app(cls.app), slug)
        return getattr(cls, f"service.{slug}")

    @classmethod
    def read_field_inputs(cls, row: dict, given: dict) -> tuple[dict, dict]:
        """For each input named like a field of the record, with ``row``, the fields of the
        row, and ``given``, the inputs that the start gave: the value of each input that
        ``given`` leaves out, which is the field, or else its ``default`` when the field is
        empty too, and each input that ``given`` gives with another value than the field.
        A link gives the key of its row. A start gives a file by its id, and the field gives
        the file as ``RecordRow.read_fields`` reads it."""
        taken = {}
        changed = {}
        fields = {field.name: field for field in cls.list_columns()}
        for entry in cls.manifest.inputs:
            field = fields.get(entry.name)
            if not field:
                continue
            field_type = field.get_type(cls.records)
            stored = field_type.get_run_value(row.get(entry.name))
            if entry.name in given:
                # Two times with other offsets can be one time.
                if given[entry.name] != field_type.get_start_value(stored):
                    changed[entry.name] = given[entry.name]
            elif python_types.is_empty(stored) and entry.has_default:
                taken[entry.name] = entry.default
            else:
                taken[entry.name] = to_jsonable_python(stored)
        return taken, changed

    @classmethod
    def take_inputs(cls, values: dict) -> dict:
        """Those of ``values``, by name, that a start which no person makes gives to the
        inputs: each one that is not empty, and that no field of the record has the name of,
        because the run reads such an input from the row."""
        record = cls.get_record()
        fields = record.fields_by_name if record else {}
        return {
            entry.name: values[entry.name]
            for entry in cls.manifest.inputs
            if entry.name not in fields and not python_types.is_empty(values.get(entry.name))
        }

    @classmethod
    async def check_start(
        cls, session: AsyncSession, given: dict, row: StoredSubject | None, *, guest: str | None
    ) -> dict:
        """Raise ``StartRefusedError`` when no run can start on ``row`` with the inputs
        ``given``: a value does not fit its input, a link names no row, a ``user`` input names
        nobody who can use the app, a ``file`` input names no file of the app, an input typed
        with a service names no account of its install, or a need is empty. Give the inputs of
        the start: ``given`` with the ID of each account, as ``check_granted_accounts`` gives
        it."""
        declarations = cls.manifest.list_input_declarations(cls.records)
        # A Workflow file has no app.
        app = registry.get_app(cls.app) if cls.app else None
        try:
            values = cls._run_input_model.model_validate(given)
            for name, declaration in declarations.items():
                value = given.get(name)
                if value:
                    await declaration.get_type(cls.records).check_start_value(session, app, value)
            inputs = await models.check_granted_accounts(declarations.values(), given)
            await cls.check_needs(session, values.model_dump(exclude_none=True), row, guest=guest)
        except pydantic.ValidationError as error:
            raise exceptions.StartRefusedError(python_types.get_reasons(error), []) from error
        except exceptions.RowRefusedError as error:
            raise exceptions.StartRefusedError(str(error), []) from error
        return inputs

    @classmethod
    async def check_needs(
        cls,
        session: AsyncSession,
        given: dict,
        row: StoredSubject | None,
        *,
        guest: str | None,
    ) -> None:
        """Raise ``StartRefusedError`` with each of the ``needs`` that is empty for a start on
        ``row`` with the inputs ``given``, as ``python_types.is_empty_need`` says. Druks reads
        each need in the row that a link of ``given`` names, or else in ``given``, or else in
        ``row``. Raises ``RowRefusedError`` for a link of ``given`` whose key names no row that
        ``guest`` sees."""
        record = cls.get_record()
        fields = record.fields_by_name if record else {}
        declarations = cls.manifest.list_input_declarations(cls.records)
        linked = await cls.find_linked_rows(session, declarations.values(), given, guest=guest)
        empty = []
        for need in cls.manifest.needs:
            first, *rest = need.split(".")
            if first in constants.FACTS:
                continue
            found = None
            if first in linked:
                row_class = cls.get_row_class(declarations[first])
                found = await row_class.find_empty_need(
                    session, need, linked[first], rest, started=row, given=given
                )
            elif row and first not in given and first in fields:
                found = await type(row).find_empty_need(
                    session, need, row.id, [first, *rest], started=row, given=given
                )
            elif python_types.is_empty_need(given.get(first)):
                found = models.EmptyNeed(need, declarations[first])
            if found:
                empty.append(found)
        if empty:
            paths = ", ".join(need.path for need in empty)
            raise exceptions.StartRefusedError(f"empty needs {paths}", empty)

    @classmethod
    def get_row_class(cls, entry: spec.Entry) -> type[models.RecordRow]:
        """The class of the rows that ``entry`` names."""
        # The class of a workflow of an App file is in the module of the tables of its app.
        # A Workflow file has no table, and no entry of it names a record.
        return getattr(sys.modules[cls.__module__], entry.type)

    @classmethod
    async def find_linked_rows(
        cls,
        session: AsyncSession,
        entries: Iterable[spec.Entry],
        given: dict,
        *,
        guest: str | None,
    ) -> dict[str, int]:
        """The id of the row that each link of ``entries`` names in ``given``, by the name of
        the entry. For a guest, this also refuses a link inside an item of a list."""
        linked = {}
        for entry in entries:
            if entry.name in given:
                value = given[entry.name]
                if entry.links_to_row(cls.records):
                    linked[entry.name] = await cls.get_row_class(entry).find_row_id(
                        session, entry.name, value, guest=guest
                    )
                elif guest and (entry.fields or entry.lists_rows(cls.records)):
                    children = entry.fields or cls.records[entry.type].stored_fields
                    for item in entry.list_items(value):
                        await cls.find_linked_rows(session, children, item, guest=guest)
        return linked

    async def list_change_starts(
        self, session: AsyncSession, changed: models.Changes
    ) -> list[dict]:
        """What ``changed``, a change of rows by a step of this run, starts, as
        ``Start.list_for_change`` lists it. The change starts no run of this workflow, on any
        row.

        The step lists the starts in the transaction of its write. So when Druks stops after
        the write and before DBOS records the step, the step runs again, finds no change, and
        lists nothing: the change then starts no run."""
        starts = await Start.list_for_change(session, registry.get_app(self.app), changed)
        return [start.as_dict() for start in starts if start.listener.kind != self.kind]

    async def start_listed(self, listed: list[dict]) -> None:
        """Start ``listed``, the starts that a checkpoint of this run holds, in its body, as
        ``Start.run_listed`` says. Record one feed line of this run for each start that did
        not start."""
        for start in await Start.run_listed(listed):
            if start.is_refused:
                await self._announce(
                    "workflow.not_started", {"summary": start.line}, is_feed_only=True
                )

    @classmethod
    def get_empty_note(cls) -> dict:
        """The note of the person in a workflow with ``requestChanges``, null until a
        request."""
        return {"note": None} if cls.manifest.can_request_changes else {}

    @step(name="run.values")
    async def read_values(self) -> dict:
        """The inputs of the start and the two times that Druks gives. ``started_at`` is when
        the run first started: a replay and a retry keep it. ``since`` is the ``started_at``
        of the last run of the workflow on the row that finished, and it is empty when no
        run did, or when the workflow has no record. Both are in the time zone of the
        account of the run.

        An input named like a field of the record that the start left out takes the value of
        the field, or else its ``default`` when the field is empty too. A link gives the key
        of its row. This writes such an input that the start gave to the field, when the row
        holds another value, and the body then records a feed line with the names of those
        fields."""
        values = self.input.model_dump(mode="json")
        given = self.input.model_dump(exclude_none=True)
        zone = ZoneInfo(self.account.local_timezone)
        columns = {field.name: field for field in self.list_columns()}
        fields = {}
        starts = []
        async with step_session() as session:
            run = await session.get(Run, self.workflow_id)
            started_at = (await run.get_first_started_at()).astimezone(zone)
            values |= {"started_at": started_at.isoformat(), "since": None}
            if self.manifest.record:
                row = await self.subject
                finished_run = await Run.get_latest_for_subject(
                    session,
                    subject_app=row.subject_app,
                    subject_type=row.subject_type,
                    subject_id=str(row.id),
                    kind=self.kind,
                    state=RunState.FINISHED,
                )
                if finished_run:
                    since = (await finished_run.get_first_started_at()).astimezone(zone)
                    values["since"] = since.isoformat()
                if any(entry.name in columns for entry in self.manifest.inputs):
                    stored = await type(row).read_fields(session, row.id)
                    taken, fields = self.read_field_inputs(stored, given)
                    values |= taken
                    if fields:
                        changed = await type(row).write_fields(
                            session,
                            row.id,
                            fields,
                            failure=f"The inputs of the workflow '{self.kind}'",
                        )
                        starts = await self.list_change_starts(session, changed)
            # The run reads a file that the start gave as what the file is, as a row holds it.
            for entry in self.manifest.inputs:
                field = columns.get(entry.name, entry)
                if entry.name in given and field.holds_one("file"):
                    values[entry.name] = StoredFile.model_validate(
                        await session.get(FileRecord, given[entry.name])
                    ).model_dump()
        return {"values": values, "written": list(fields), "starts": starts}

    @step(name="run.agent")
    async def find_agent(self, values: dict) -> str:
        """The id of the saved agent that the workflow names, or that the input or the
        field that ``agent`` reads names. ``values`` are the values of the start. A private
        agent works only for its owner, and a schedule or an event starts a workflow for
        the default account, so the run fails for a private agent, and when no agent has the
        slug."""
        slug = self.manifest.agent
        source = self.manifest.agent_source
        slug_place = f"the {source}" if source else "'agent'"
        async with step_session() as session:
            if agent_read := self.manifest.agent_read:
                root, name = agent_read
                if root == "workflow":
                    slug = values[name]
                else:
                    slug = (await self.subject).read_value(name)
                if not slug:
                    raise FatalError(
                        f"The workflow '{self.kind}' takes its agent from the {source}, "
                        f"and the {source} is empty. Give it the slug of an agent, then "
                        "start the workflow again."
                    )
            agent = await Agent.get_for_slug(session, slug)
        source_note = f" in the {source}" if source else ""
        failure = f"The workflow '{self.kind}' names the agent '{slug}'{source_note}, and"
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

    @step(name="run.repository", retries=4)
    async def pin_repository(self, values: dict) -> dict | None:
        """The pin of the run, as ``PinnedWorkspace.read_pin`` gives it for its repository."""
        root, name = self.find_repository()
        if root == "record":
            # The row, after the first checkpoint wrote to it what the start gave.
            async with step_session() as session:
                row = await self.subject
                values = await type(row).read_fields(session, row.id)
        return await steps.PinnedWorkspace.read_pin(values[name])

    @step(name="run.version")
    async def save_version(self, value: str, version: str) -> None:
        """Save ``value`` and its ``version`` on the row as what this workflow last
        finished on, which the next tick compares, as ``TickedWorkflow`` says."""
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

    # The run ends its body after this step, and only a run that finishes gets there.
    # Its own work is done, so a failure that passes gets more attempts.
    @step(name="run.listeners", retries=4)
    async def list_finish_starts(self, held: dict) -> list[dict]:
        """What the end of the run starts: one start, as ``Start.as_dict`` gives it, for each
        workflow that ``list_finish_listeners`` gives, as the account of the run. It reads the
        needs and starts nothing: the body starts each run, so a replay starts none again.

        A workflow with a record starts on the row of the run, and one with no record
        starts with no row. A row that is gone lists nothing. ``held`` holds the inputs and
        the outputs of the run, by name, and ``take_inputs`` of each workflow takes its inputs
        from them. A ``file`` input takes the id of the file.

        A workflow that cannot start holds why as its ``reason``: a value that does not fit
        an input, or its empty needs."""
        listed = []
        async with step_session() as session:
            row = await self.subject if self.manifest.record else None
            for listener in self.list_finish_listeners():
                has_record = bool(listener.manifest.record)
                if has_record and not row:
                    continue
                given = listener.take_inputs(held)
                for entry in listener.manifest.inputs:
                    if entry.name in given:
                        entry_type = entry.get_type(listener.records)
                        given[entry.name] = entry_type.get_start_value(given[entry.name])
                start = Start(
                    listener,
                    row if has_record else None,
                    inputs=given,
                    # The feed of the run holds the line, and the run is on that row.
                    label=listener.manifest.name,
                )
                await start.check(session)
                listed.append(start.as_dict())
        return listed

    @classmethod
    def list_finish_listeners(cls) -> "list[type[ManifestWorkflow]]":
        """The workflows of the files that name this one in ``onWorkflowFinished``. A
        workflow of an App file names a workflow of its own file before a Workflow file of
        the same name, so a finished Workflow file does not start it then."""
        name = cls.kind.rpartition(".")[-1]
        return [
            listener
            for listener in registry.iter_workflows()
            if listener.manifest
            and name in listener.manifest.runs.on_workflow_finished
            and (
                listener.app == cls.app
                or not (cls.app or registry.get_workflow(f"{listener.app}.{name}"))
            )
        ]

    async def run_multistep(self, **inputs) -> dict:
        read = await self.read_values()
        values = self.get_empty_note() | read["values"]
        if read["written"]:
            await self._announce(
                "fields.written",
                {"summary": f"inputs: {', '.join(read['written'])}"},
                is_feed_only=True,
            )
        await self.start_listed(read["starts"])
        has_status = self._has_room
        if self.manifest.agent and await self.begin_as_agent(values):
            has_status = True
        if self.find_repository():
            await self.take_repository(values)
        # A step answer joins ``values``, so the inputs of the run are kept before.
        held = {entry.name: values[entry.name] for entry in self.manifest.inputs}
        outputs, is_stopped = await self.do_steps(values, held, has_status=has_status)
        if self.manifest.runs.skip_unchanged and self.pin:
            await self.save_version(self.pin["repo"], self.pin["commit"])
        # A person who stops the run says "do not go on", so the stop starts nothing.
        if not is_stopped and self.list_finish_listeners():
            await self.start_listed(await self.list_finish_starts(held | outputs))
        return outputs

    def get_input_lines(self, values: dict) -> dict[str, str]:
        """The value of each input that fits on one line, as Markdown that shows it word for
        word, by the label of the input. A web address is a link to itself. The value of a
        file, of a sign-in or of an account of an install is an id, which names nothing to a
        person, so it is none of them."""
        lines = {}
        for entry in self.manifest.inputs:
            value = values[entry.name]
            entry_type = entry.get_type()
            if not entry_type.is_id and type(value) in (str, int, float, bool):
                line = entry_type.get_words(value)
                if line and "\n" not in line and len(line) <= constants.LINE_LENGTH:
                    shown = escape_markdown(line)
                    if constants.WEB_ADDRESS.fullmatch(line):
                        shown = f"[{shown}]({line})"
                    lines[entry.get_label()] = shown
        return lines

    async def begin_as_agent(self, values: dict) -> bool:
        """Find the saved agent of the run, and start a chat with it when the agent tells the
        outputs to the person of the run. Give whether this started the chat, which then
        shows the steps as the status of the run."""
        # Each agent step of the run reads the agent, on each replay too.
        self.agent_id = await self.find_agent(values)
        # The page of an agent reads which workflows worked as the agent.
        await engine.set_event(
            AGENT_EVENT, self.agent_id, serialization_type=WorkflowSerializationFormat.PORTABLE
        )
        # A run that a chat started has its conversation. The caller of a called run takes
        # its outputs. Only the start of a run gives it a conversation, so a replay and a
        # retry make the same choice here.
        if not self.manifest.outputs or self.conversation_id or self._is_called:
            return False
        await self.open_conversation(agent_id=self.agent_id, facts=self.get_input_lines(values))
        return True

    async def take_repository(self, values: dict) -> None:
        """Pin the repository of the run, when it has one. Each box of the run reads the pin,
        on each replay too."""
        try:
            pin = await self.pin_repository(values)
        except dbos_error.DBOSMaxStepRetriesExceeded as error:
            # DBOS tries the read again on each failure, and keeps them. The last one
            # says why the run stops.
            raise error.errors[-1] from error
        self.work_at(pin)

    def work_at(self, pin: dict | None) -> None:
        if pin:
            self.pin = pin
            self.workspace_class = steps.PinnedWorkspace

    async def do_steps(self, values: dict, held: dict, *, has_status: bool) -> tuple[dict, bool]:
        """Do each step from the top, with ``values``, the values of the run, and ``held``, its
        inputs. Give the outputs of the workflow that the steps wrote, and whether a person
        stopped the run.

        After a step that its ``needs`` or ``when`` skipped, the body records a feed line
        with the name of the step, and the run has no answer of that step. After ``stop``,
        it records a feed line with the name of the person, and the run ends there. The run
        also ends at an ``ask`` step that has nothing to ask. After a request for changes, it
        records a feed line with the name of the person and the note, and does each step
        again from the step that ``requestChanges`` names, which reads the note as
        ``workflow.note``.

        ``has_status`` says that the chat of the run shows its steps as its status."""
        runners = list(self.runners.values())
        step_names = list(self.runners)
        # The step that gave each value last, by the name of the value.
        given_by = {}
        # What the status in the chat says of each step that ended, by the name of the step.
        ended = {}
        is_stopped = False
        position = 0
        while position < len(runners):
            runner = runners[position]
            name = runner.step.name
            position += 1
            if has_status:
                # After a request for changes, the steps from the named step are not finished.
                ended = {each: ended[each] for each in step_names[: position - 1]}
                await self.report_steps(ended | {name: ui.StatusValue("running", tone="active")})
            ended[name] = ui.StatusValue("finished", tone="success")
            # What each value that the step gave before a request for changes falls back to
            # when the new answer leaves it out: the input of that name, or nothing.
            fallbacks = {each: held.get(each) for each, giver in given_by.items() if giver == name}
            try:
                result = await runner.do(self, values, fallbacks)
            except exceptions.ChangesRequestedError as request:
                person = f" by {request.answered_by}" if request.answered_by else ""
                await self._announce(
                    "changes.requested",
                    {"summary": f"{name}: changes requested{person}: {request.note}"},
                    is_feed_only=True,
                )
                values["note"] = request.note
                position = step_names.index(runner.step.request_changes)
                continue
            except exceptions.NothingToAskError:
                ended[name] = ui.StatusValue("skipped")
                break
            except exceptions.StepStoppedError as stopped:
                person = f" by {stopped.answered_by}" if stopped.answered_by else ""
                await self._announce(
                    "run.stopped", {"summary": f"{name}: stopped{person}"}, is_feed_only=True
                )
                if not runner.is_finished_by_stop:
                    ended[name] = ui.StatusValue("skipped")
                is_stopped = True
                break
            result = result or {}
            answer = result.get("answer", {})
            values |= result.get("edited", {}) | fallbacks | answer
            given_by = {
                each: giver for each, giver in given_by.items() if each not in fallbacks
            } | dict.fromkeys(answer, name)
            if not result:
                ended[name] = ui.StatusValue("skipped")
                await self._announce("step.skipped", {"summary": name}, is_feed_only=True)
            elif runner.step.announce:
                summary = await runner.get_checkpoint(self, "announce")(values)
                await self.announce("step.announced", step=name, summary=summary)
        if has_status:
            await self.report_steps(ended)
        outputs = {
            output.name: values[output.name]
            for output in self.manifest.outputs
            if output.name in given_by
        }
        return outputs, is_stopped

    async def report_steps(self, statuses: dict[str, ui.StatusValue]) -> None:
        """Show the steps as the status of the run. ``statuses`` gives the status of each step
        that the run began, by its name."""
        not_reached = ui.StatusValue("not reached")
        shown = [
            ui.ProgressStep(label=runner.step.get_label(), status=statuses.get(name, not_reached))
            for name, runner in self.runners.items()
        ]
        await self.report([ui.Progress("Steps", steps=shown)])

    async def try_step(self, name: str, sample: dict) -> dict:
        """Run the step ``name`` on ``sample``, ``{"record": ..., "workflow": ...}``, as
        ``druks check manifest --step`` asks. The step reads the record from the sample,
        and the values of the run from it as a run reads them from its start and its row.
        ``started_at`` is now and ``since`` is empty, unless the sample gives them. The step
        then does what it does in a run, from the same code, and saves nothing.

        Return ``{"skipped": reason}`` when its ``needs`` or ``when`` skip the step,
        ``{"prompt": ..., "outputs": ...}`` for a step that an agent answers, with the
        prompt that the agent would get and the JSON schema of its answer, and
        ``{"answer": ...}`` for each other step. No agent is called. An ``ask`` step, and a
        sample with a name that the step cannot read, raise ``StepCheckError``."""
        return await self.runners[name].try_sample(self, sample)

    def read_sample(self, sample: dict, name: str) -> dict:
        """What the step ``name`` reads of ``sample``, in the shape of what a step first reads
        in a run. ``StepCheckError`` when the sample holds what the step cannot read."""
        record = self.get_record()
        if type(sample) is not dict or not all(
            type(sample.get(part, {})) is dict for part in ("record", "workflow")
        ):
            raise exceptions.StepCheckError(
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
                f"The record '{record.name}' has no field {', '.join(extra)}. Name only "
                "fields of the record in the 'record' of the sample."
            )
        if extra := sorted(set(given_values) - self.runners[name].readable_names):
            refusals.append(
                f"The workflow '{self.kind}' has no input and no output before the step "
                f"'{name}' named {', '.join(extra)}. Name only these in the 'workflow' of the "
                "sample."
            )
        if refusals:
            raise exceptions.StepCheckError("\n".join(refusals))
        now = TemplateTime.now(UTC)
        values = self.get_empty_note() | {entry.name: None for entry in self.manifest.inputs}
        values |= {
            "started_at": now.astimezone(ZoneInfo(self.account.local_timezone)).isoformat(),
            "since": None,
        }
        values |= self.read_field_inputs(row, given_values)[0]
        values |= given_values
        return {"record": row if record else None, "workflow": values, "now": now}

    @classmethod
    async def list_changed_fields(
        cls, session: AsyncSession, run: Run, shown: dict
    ) -> dict[str, str]:
        """The label of each value of ``shown`` that the row of ``run`` no longer holds, by
        the name of its field. ``shown`` holds values of the approval that the question of
        ``run`` asks for, as ``Record.get_covered_values`` gives them. A change of the file
        can take a field out of the approval while the question is open."""
        record = cls.get_record()
        fields = record.fields_by_name
        approvals = {field.name: field for field in record.list_fields_of("approval")}
        subject = await run.get_subject()
        table = cls.subject.__table__
        query = cls.subject.select_rows(table).where(table.c.id == int(subject["id"]))
        row = (await session.execute(query)).mappings().one()
        covered = record.get_covered_values(approvals[run.input_request["approves"]], row)
        return {
            name: fields[name].get_label()
            for name, value in shown.items()
            if name in covered and covered[name] != value
        }


class TickedWorkflow(ManifestWorkflow):
    """A workflow with a record and a cron in ``onSchedule``. Each tick of the cron runs
    ``dispatch``, which starts one run for each row."""

    abstract = True

    @step(name="schedule.tick")
    async def list_tick_starts(self) -> dict:
        """List one start of the workflow for each row of its record that a tick starts, in
        the order of the ids, with no input, as the owner of the row when the row belongs to
        one account, else as the default account. A row with an empty need gets no run. This
        starts nothing: ``dispatch`` starts each run in the body of the tick.

        With ``skipUnchanged``, a row also gets no run when nothing changed for it since the
        last finished run of the workflow on it. That run saved the value of the field that
        changes and its version. The row changed when the field holds another value, or when
        the type of the field says that the value is no longer at that version, as
        ``FieldType.is_unchanged`` says. The tick asks with no transaction open. It writes nothing,
        so a step that runs again lists the same rows.

        Each row shows by its title, or by its key if the title is absent or empty.
        A row that belongs to one account shows as "row <id>". Give the starts, each as
        ``Start.as_dict`` gives it and with how its row shows as ``name``; the rows not
        started, each with its empty needs; and the rows that did not change, each with the
        version that its last finished run saved."""
        cls = type(self)
        table = cls.subject.__table__
        # The check gives the record of a workflow with ``skipUnchanged`` such a field.
        versioned_field = self.manifest.runs.skip_unchanged and next(
            field
            for field in self.get_record().fields
            if field.get_type(cls.records).tells_change and not field.many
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
        # The value and the saved version of each row that may not have changed.
        saved = {}
        async with step_session() as session:
            default_account = await Account.get_for_run(session, account_id=None)
            rows = (await session.scalars(select(cls.subject).order_by(cls.subject.id))).all()
            for row in rows:
                start = Start(cls, row, account_id=row.owner_id or default_account.id)
                start.name = name(row)
                await start.check_needs(session)
                if start.is_refused:
                    paths = [need.path for need in start.needs]
                    not_started.append({"id": row.id, "key": start.name, "needs": paths})
                else:
                    starts[row.id] = start
            if versioned_field:
                query = select(table.c.id, table.c[versioned_field.name], cls.subject.versions)
                saved = {
                    row_id: (value, versions[cls.kind]["version"])
                    for row_id, value, versions in (await session.execute(query)).all()
                    # Another workflow on the record saves its own version beside this one.
                    if value
                    and row_id in starts
                    and (versions or {}).get(cls.kind, {}).get("value") == value
                }
        up_to_date = []
        for row_id, (value, version) in saved.items():
            if await versioned_field.get_type(cls.records).is_unchanged(value, version):
                shown = starts.pop(row_id).name
                up_to_date.append({"id": row_id, "key": shown, "version": version})
        async with step_session() as session:
            # A row removed since the first read is gone, and gets no run.
            kept = await session.scalars(
                select(cls.subject.id).where(cls.subject.id.in_(starts)).order_by(cls.subject.id)
            )
            listed = [starts[row_id].as_dict() for row_id in kept]
        return {"starts": listed, "empty_needs": not_started, "up_to_date": up_to_date}

    @classmethod
    async def dispatch(cls) -> None:
        """Run the step ``schedule.tick``, and start each run that the step lists, as
        ``Start.run_for_trigger`` says. DBOS records each start as a child of the tick, so
        a replay starts no run again. Set the result as the event ``rows`` of the tick in
        portable JSON, which the Schedules page reads: the rows started, each with its run,
        and what the step gives for the other rows."""
        # A tick has no run, so the step runs on a bare instance, which holds nothing.
        listed = await cls().list_tick_starts()
        started = await Start.run_for_trigger(listed["starts"], f"The tick of {cls.kind}")
        result = {
            "started": [
                {"id": start.row_id, "key": start.name, "run": start.run_id} for start in started
            ],
            "empty_needs": listed["empty_needs"],
            "up_to_date": listed["up_to_date"],
        }
        await engine.set_event(
            "rows", result, serialization_type=WorkflowSerializationFormat.PORTABLE
        )


class TimedWorkflow(ManifestWorkflow):
    """A workflow with a record and a ``time`` field in ``onSchedule``. ``run_timer`` starts one
    run on a row at the time that the field holds."""

    abstract = True

    # A timer starts its run once, so a failure that passes gets more attempts.
    @step(name="schedule.time", retries=4)
    async def list_timer_starts(
        self, row_id: int, time: datetime, account_id: str | None
    ) -> list[dict]:
        """List the start of the workflow on the row with the id ``row_id``, with no input, as
        the account ``account_id``, when the ``time`` field that ``onSchedule`` names still
        holds ``time``. A removed row, and a field that holds another time or none, list
        nothing. It writes nothing and starts nothing: ``run_timer`` starts the run in its
        body.

        A timer with no account, which ``set_held_timers`` sets, starts as the owner of
        the row when the row belongs to one account, else as the default account, as a tick
        does. A row with an empty need holds that as the ``reason`` of its start."""
        cls = type(self)
        async with step_session() as session:
            table = cls.subject.__table__
            held = await session.scalar(
                select(table.c[self.manifest.runs.on_schedule]).where(table.c.id == row_id)
            )
            # A removed row holds no time. Python compares two times by their instant.
            if held == time:
                row = await session.get(cls.subject, row_id)
                account = await Account.get_for_run(session, account_id or row.owner_id)
                start = Start(cls, row, account_id=account.id)
                await start.check(session)
                return [start.as_dict()]
        return []


@engine.workflow(name=constants.TIMER_WORKFLOW)
async def run_timer(kind: str, row_id: int, time: str, account_id: str | None) -> None:
    """The timer that ``RecordRow.set_timer`` sets. Run the step ``schedule.time`` of the
    workflow ``kind``, and start the run that the step lists, as
    ``Start.run_for_trigger`` says. DBOS records the start as a child of the timer, so a
    replay starts no run again. A workflow that the files no longer hold, or that no longer
    runs on a ``time`` field, starts nothing, and the timer finishes."""
    workflow = registry.get_workflow(kind)
    if workflow and issubclass(workflow, TimedWorkflow):
        # A timer has no run, so the step runs on a bare instance, which holds nothing.
        listed = await workflow().list_timer_starts(
            row_id, datetime.fromisoformat(time), account_id
        )
        await Start.run_for_trigger(listed, f"The timer of {kind}")


async def set_held_timers(app: type[App]) -> None:
    """The ``on_startup`` of an App file. Set the timer of each row that holds a time
    ahead in the ``time`` field that the ``onSchedule`` of a workflow names, as
    ``RecordRow.set_timer`` does for a write. A row that has its timer keeps it, with the
    account of its write. A timer set here has no account, as the row does not record who
    wrote the time, so ``list_timer_starts`` lists its run as the owner of the row, else as
    the default account. So a row that held its time before the file named the field
    gets its run, and so does each row after DBOS lost its timers."""
    module = sys.modules[f"{app.package}.manifest"]
    async with step_session() as session:
        for workflow in app.manifest.workflows:
            if workflow.record and workflow.runs.time_field:
                model = getattr(module, workflow.record)
                held = await model.set_held_timers(session, workflow)
                logger.info(
                    "%s.%s: %d rows hold a time ahead in %s, and each has its timer. A timer "
                    "that Druks set at its start runs as the owner of the row, else as the "
                    "default account.",
                    app.name,
                    workflow.name,
                    held,
                    workflow.runs.time_field,
                )
