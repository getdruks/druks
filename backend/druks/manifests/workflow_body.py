import logging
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
from sqlalchemy.exc import IntegrityError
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
from .datastructures import Changes, EmptyNeed
from .field_types import check_granted_accounts
from .starts import Start

logger = logging.getLogger(__name__)


class ManifestWorkflow(Workflow):
    """``loader.declare_workflow`` makes one subclass for each workflow of an App file or of a
    Workflow file."""

    abstract = True
    # The records of the App file by name, and none for a Workflow file.
    records: ClassVar[dict[str, spec.Record]]
    # The parts that give a type to the values of the run, as ``ManifestSet.list_typed_values``
    # says.
    givers: ClassVar[list[spec.Entry]]
    # By the name of the step, in the order of the steps.
    runners: ClassVar[dict[str, steps.StepRunner]]

    def __init__(self) -> None:
        super().__init__()
        self.agent_id: str | None = None
        # ``steps.PinnedWorkspace`` reads these three. A step sets its level and its sign-in
        # before it asks for a box.
        self.pin: dict | None = None
        self.github_access: str | None = None
        self.github_sign_in: str | None = None

    @classmethod
    def get_file_name(cls) -> str:
        """A person allows this name on a sign-in, and the id of each instruction of the file
        starts with it."""
        return cls.app or cls.kind

    @classmethod
    def get_record(cls) -> spec.Record | None:
        return cls.records[cls.manifest.record] if cls.manifest.record else None

    @classmethod
    def list_columns(cls) -> list[spec.Field]:
        record = cls.get_record()
        return record.list_column_fields(cls.records) if record else []

    @classmethod
    def find_repository(cls) -> tuple[str, str] | None:
        """``("record", <field>)``, or else ``("workflow", <input>)``, for the first that
        holds one repository. A list of repositories gives no checkout."""
        for root, entries in (("record", cls.list_columns()), ("workflow", cls.manifest.inputs)):
            for entry in entries:
                if entry.holds_one("repository"):
                    return root, entry.name

    @classmethod
    def get_service(cls, slug: str) -> ScopedService:
        if cls.app:
            return getattr(registry.get_app(cls.app), slug)
        # ``loader.declare_workflow_file`` writes the name with a dot, so a service can never
        # take the place of a method.
        return getattr(cls, f"service.{slug}")

    @classmethod
    def read_field_inputs(cls, row: dict, given: dict) -> tuple[dict, dict]:
        """Two dicts for the inputs that have the name of a field of the record: the values
        of those that ``given`` leaves out, from ``row`` or else the ``default``, and the
        values of ``given`` that differ from ``row``."""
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
        """The inputs that an event or a finished run gives from ``values``."""
        record = cls.get_record()
        fields = record.fields_by_name if record else {}
        # The run reads an input that has the name of a field from the row.
        return {
            entry.name: values[entry.name]
            for entry in cls.manifest.inputs
            if entry.name not in fields and not python_types.is_empty(values.get(entry.name))
        }

    @classmethod
    async def check_start(
        cls, session: AsyncSession, given: dict, row: StoredSubject | None, *, guest: str | None
    ) -> dict:
        """Give ``given`` as the inputs of the run, with the ID of each account at a service.
        Raises ``StartRefusedError`` when no run can start on ``row`` with these inputs."""
        declarations = cls.manifest.list_input_declarations(cls.records)
        app = registry.get_app(cls.app) if cls.app else None
        try:
            values = cls._run_input_model.model_validate(given)
            for name, declaration in declarations.items():
                value = given.get(name)
                if value:
                    await declaration.get_type(cls.records).get_column_value(session, app, value)
            inputs = await check_granted_accounts(declarations.values(), given)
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
        """Raise ``StartRefusedError`` when one of the ``needs`` is empty. Druks reads each
        need in the row that a link of ``given`` names, or else in ``given``, or else in
        ``row``. A link to a row that ``guest`` does not see raises ``RowRefusedError``."""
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
                app = registry.get_app(cls.app)
                model = models.RecordRow.get_class(app, declarations[first].type)
                found = await cls.find_empty_need(
                    session, need, model, linked[first], rest, started=row, given=given
                )
            elif row and first not in given and first in fields:
                found = await cls.find_empty_need(
                    session, need, type(row), row.id, [first, *rest], started=row, given=given
                )
            elif python_types.is_empty_need(given.get(first)):
                found = EmptyNeed(need, declarations[first])
            if found:
                empty.append(found)
        if empty:
            paths = ", ".join(need.path for need in empty)
            raise exceptions.StartRefusedError(f"empty needs {paths}", empty)

    @classmethod
    async def find_empty_need(
        cls,
        session: AsyncSession,
        need: str,
        model: type[models.RecordRow],
        row_id: int,
        path: list[str],
        *,
        started: StoredSubject | None,
        given: dict,
    ) -> EmptyNeed | None:
        """The first field without a value along ``path``, from the row ``row_id`` of
        ``model``, or None when each field has one. Each name of ``path`` but the last is a
        link."""
        for name in path:
            field = model.record.fields_by_name[name]
            # The start writes its inputs to its row before the first step, so an approval on
            # that row is read with them.
            is_started = type(started) is model and started.id == row_id
            value = await field.get_type(cls.records).read_from(
                session, model, row_id, given if is_started else {}
            )
            if python_types.is_empty_need(value):
                return EmptyNeed(need, field, model, row_id)
            if not field.links_to_row(cls.records):
                return
            model, row_id = model.get_model(field.type), value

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
        the entry."""
        linked = {}
        for entry in entries:
            if entry.name not in given:
                continue
            value = given[entry.name]
            has_items = bool(entry.fields) or entry.lists_rows(cls.records)
            if entry.links_to_row(cls.records):
                model = models.RecordRow.get_class(registry.get_app(cls.app), entry.type)
                linked[entry.name] = await model.get_row_id(session, entry.name, value, guest=guest)
            elif guest and has_items:
                # These ids are not kept. The read refuses a row that the guest does not see.
                children = entry.fields or cls.records[entry.type].stored_fields
                for item in entry.list_items(value):
                    await cls.find_linked_rows(session, children, item, guest=guest)
        return linked

    @staticmethod
    async def write_fields(
        session: AsyncSession, row: models.RecordRow, fields: dict, *, failure: str
    ) -> Changes:
        """A value that the row refuses raises ``FatalError``, whose message starts with
        ``failure``."""
        try:
            return await type(row).update_row(session, row.id, fields)
        except exceptions.RowRefusedError as error:
            raise FatalError(f"{failure} wrote no field: {error}") from error
        except IntegrityError as error:
            raise FatalError(
                f"{failure} wrote no field, because the {row.record.get_label()} "
                f"refused the value: {error.orig}"
            ) from error

    async def list_change_starts(self, session: AsyncSession, changed: Changes) -> list[dict]:
        """What ``changed``, a change of rows by a step of this run, starts. Call it in the
        transaction of the write. If Druks stops after the commit and before DBOS records the
        step, the step runs again and finds no change, so the change starts no run."""
        starts = await Start.list_for_change(session, registry.get_app(self.app), changed)
        # A workflow that writes what it listens to would start itself with no end. The check
        # for circles of the files counts on this.
        return [start.as_dict() for start in starts if start.workflow.kind != self.kind]

    async def start_listed(self, listed: list[dict]) -> None:
        """Start ``listed`` in the body, and record a feed line of this run for each start
        that did not start."""
        for start in await Start.start_listed(listed):
            if start.is_refused:
                await self._announce(
                    "workflow.not_started", {"summary": start.line}, is_feed_only=True
                )

    @classmethod
    def get_empty_note(cls) -> dict:
        return {"note": None} if cls.manifest.can_request_changes else {}

    # Runs in flight hold the names of the checkpoints, their order and their stored values.
    # A new version of Druks replays these runs on its own code, and cancels only those whose
    # file changed. So a change of a checkpoint here can fail them.
    @step(name="run.values")
    async def read_values(self) -> dict:
        """``values``, the values of the run; ``written``, the inputs that this step wrote to
        the row; and ``starts``, what that write starts."""
        # The templates read each input, so ``values`` has the empty ones too. Only what the
        # start gave goes to the row.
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
                        changed = await self.write_fields(
                            session,
                            row,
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
        # A schedule or an event runs a workflow as the default account, and a private agent
        # works only for its owner.
        if agent.is_private:
            raise FatalError(
                f"{failure} that agent is private. A workflow runs only as an agent for "
                "Everyone. Make the agent public, or name another agent, then start the "
                "workflow again."
            )
        return agent.id

    # The read asks GitHub, which can fail for a moment. A ``FatalError`` gets no new try.
    @step(name="run.repository", retries=4)
    async def pin_repository(self, values: dict) -> dict | None:
        root, name = self.find_repository()
        repository = values.get(name)
        if root == "record":
            # The row, after the first checkpoint wrote to it what the start gave.
            async with step_session():
                repository = (await self.subject).read_value(name)
        return await steps.PinnedWorkspace.read_pin(repository)

    @step(name="run.version")
    async def save_version(self, value: str, version: str) -> None:
        subject = type(self).subject
        saved = func.coalesce(subject.versions, literal({}, JSONB))
        async with step_session() as session:
            row = await self.subject
            # Another workflow on the record saves its version in the same column. One
            # statement, because a read before the write can lose that version.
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

    # The run has done its work, so a failure that passes gets more attempts.
    @step(name="run.listeners", retries=4)
    async def list_finish_starts(
        self, listeners: "list[type[ManifestWorkflow]]", values: dict
    ) -> list[dict]:
        """The starts that the end of the run makes, each as ``Start.as_dict`` gives it.
        ``values`` holds the inputs and the outputs of the run, by name."""
        listed = []
        async with step_session() as session:
            row = await self.subject if self.manifest.record else None
            for listener in listeners:
                has_record = bool(listener.manifest.record)
                if has_record and not row:
                    continue
                given = listener.take_inputs(values)
                for entry in listener.manifest.inputs:
                    if entry.name in given:
                        # A run holds a file as what it is, and a start gives it by its id.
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
        name = cls.kind.rpartition(".")[-1]
        listeners = []
        for listener in registry.iter_workflows():
            if not listener.manifest or name not in listener.manifest.runs.on_workflow_finished:
                continue
            # In an App file, a name means a workflow of that file, and else a Workflow file. This
            # compares names, because a run of an earlier release has another class.
            app = listener.app
            if app != cls.app and (cls.app or registry.get_workflow(f"{app}.{name}")):
                continue
            listeners.append(listener)
        return listeners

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
        # Copied before the steps, whose answers join ``values``.
        run_inputs = {entry.name: values[entry.name] for entry in self.manifest.inputs}
        outputs, is_stopped = await self.do_steps(values, run_inputs, has_status=has_status)
        # Only after the steps: a run that fails saves nothing, so the next tick runs its row
        # again. A run that a person stopped saves too.
        if self.manifest.runs.skip_unchanged and self.pin:
            await self.save_version(self.pin["repo"], self.pin["commit"])
        # A person who stops the run says "do not go on", so the stop starts nothing.
        listeners = [] if is_stopped else self.list_finish_listeners()
        if listeners:
            listed = await self.list_finish_starts(listeners, run_inputs | outputs)
            await self.start_listed(listed)
        return outputs

    def get_input_lines(self, values: dict) -> dict[str, str]:
        """The inputs that fit on one line, as Markdown, by the label of the input."""
        lines = {}
        for entry in self.manifest.inputs:
            value = values[entry.name]
            entry_type = entry.get_type()
            # An id, such as that of a file or a sign-in, names nothing to a person.
            if entry_type.is_id or type(value) not in (str, int, float, bool):
                continue
            line = entry_type.get_words(value)
            if not line or "\n" in line or len(line) > constants.LINE_LENGTH:
                continue
            shown = escape_markdown(line)
            if constants.WEB_ADDRESS.fullmatch(line):
                shown = f"[{shown}]({line})"
            lines[entry.get_label()] = shown
        return lines

    async def begin_as_agent(self, values: dict) -> bool:
        """Whether this started a chat for the run, which then shows the steps as its
        status."""
        # Set outside the step, so a replay sets it too: each agent step of the run reads it.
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
        try:
            pin = await self.pin_repository(values)
        except dbos_error.DBOSMaxStepRetriesExceeded as error:
            # DBOS tries the read again on each failure, and keeps them. The last one
            # says why the run stops.
            raise error.errors[-1] from error
        # Set outside the step, so a replay sets it too: each box of the run reads it.
        self.work_at(pin)

    def work_at(self, pin: dict | None) -> None:
        if pin:
            self.pin = pin
            self.workspace_class = steps.PinnedWorkspace

    async def do_steps(self, values: dict, inputs: dict, *, has_status: bool) -> tuple[dict, bool]:
        """Give the outputs of the workflow that the steps wrote, and whether a person stopped
        the run. ``has_status`` says that the chat of the run shows its steps."""
        runners = list(self.runners.values())
        step_names = list(self.runners)
        given_by = {}
        statuses = {}
        is_stopped = False
        position = 0
        while position < len(runners):
            runner = runners[position]
            name = runner.step.name
            position += 1
            if has_status:
                # After a request for changes, the steps from the named step are not finished.
                statuses = {each: statuses[each] for each in step_names[: position - 1]}
                await self.report_steps(statuses | {name: ui.StatusValue("running", tone="active")})
            statuses[name] = ui.StatusValue("finished", tone="success")
            # What each value that the step gave before a request for changes falls back to
            # when the new answer leaves it out: the input of that name, or nothing.
            fallbacks = {
                each: inputs.get(each) for each, giver in given_by.items() if giver == name
            }
            try:
                result = await runner.do(self, values, fallbacks) or {}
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
                statuses[name] = ui.StatusValue("skipped")
                break
            except exceptions.StepStoppedError as stopped:
                person = f" by {stopped.answered_by}" if stopped.answered_by else ""
                await self._announce(
                    "run.stopped", {"summary": f"{name}: stopped{person}"}, is_feed_only=True
                )
                if not runner.is_finished_by_stop:
                    statuses[name] = ui.StatusValue("skipped")
                is_stopped = True
                break
            answer = result.get("answer", {})
            # The order is the precedence: the new answer, then the fallback, then the text
            # that a person edited.
            values |= result.get("edited", {}) | fallbacks | answer
            given_by = {
                each: giver for each, giver in given_by.items() if each not in fallbacks
            } | dict.fromkeys(answer, name)
            if not result:
                statuses[name] = ui.StatusValue("skipped")
                await self._announce("step.skipped", {"summary": name}, is_feed_only=True)
            elif runner.step.announce:
                summary = await runner.get_checkpoint(self, "announce")(values)
                await self.announce("step.announced", step=name, summary=summary)
        if has_status:
            await self.report_steps(statuses)
        outputs = {
            output.name: values[output.name]
            for output in self.manifest.outputs
            if output.name in given_by
        }
        return outputs, is_stopped

    async def report_steps(self, statuses: dict[str, ui.StatusValue]) -> None:
        not_reached = ui.StatusValue("not reached")
        shown = [
            ui.ProgressStep(label=runner.step.get_label(), status=statuses.get(name, not_reached))
            for name, runner in self.runners.items()
        ]
        await self.report([ui.Progress("Steps", steps=shown)])

    async def try_step(self, name: str, sample: dict) -> dict:
        """Run the step ``name`` on ``sample``, ``{"record": ..., "workflow": ...}``, for
        ``druks check manifest --step``. It saves nothing and calls no agent.

        Return ``{"skipped": reason}``, or ``{"prompt": ..., "outputs": <JSON schema>}`` for a
        step that an agent answers, or else ``{"answer": ...}``. An ``ask`` step, and a
        sample that the step cannot read, raise ``StepCheckError``."""
        return await self.runners[name].try_sample(self, sample)

    def read_sample(self, sample: dict, name: str) -> dict:
        """``sample`` in the shape that a step first reads in a run. Raises ``StepCheckError``
        for what the step ``name`` cannot read."""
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
        """The labels, by field name, of the values of ``shown`` that the row of ``run`` no
        longer holds. ``shown`` is what ``Record.get_covered_values`` gave for the approval
        that ``run`` asks for."""
        record = cls.get_record()
        fields = record.fields_by_name
        approvals = {field.name: field for field in record.list_fields_of("approval")}
        subject = await run.get_subject()
        table = cls.subject.__table__
        query = cls.subject.select_rows(table).where(table.c.id == int(subject["id"]))
        row = (await session.execute(query)).mappings().one()
        covered = record.get_covered_values(approvals[run.input_request["approves"]], row)
        # A change of the file can take a field out of the approval while the question is
        # open.
        return {
            name: fields[name].get_label()
            for name, value in shown.items()
            if name in covered and covered[name] != value
        }


class TickedWorkflow(ManifestWorkflow):
    """A workflow with a record and a cron in ``onSchedule``."""

    abstract = True

    @step(name="schedule.tick")
    async def list_tick_starts(self) -> dict:
        """``starts``, each as ``Start.as_dict`` gives it, in the order of the ids;
        ``empty_needs``, the rows with an empty need; and ``up_to_date``, the rows that did
        not change, each with the version that its last finished run saved."""
        cls = type(self)
        versioned_field = None
        if self.manifest.runs.skip_unchanged:
            # The check gives the record of such a workflow a field that tells a change.
            versioned_field = next(
                field
                for field in self.get_record().fields
                if field.get_type(cls.records).tells_change and not field.many
            )
        # A SQL expression has no truth value.
        # ast-grep-ignore: rule-2
        is_owned = cls.subject.owner_id is not None
        empty_needs = []
        starts = {}
        saved_versions = {}
        async with step_session() as session:
            default_account = await Account.get_for_run(session, account_id=None)
            rows = (await session.scalars(select(cls.subject).order_by(cls.subject.id))).all()
            for row in rows:
                # Each person who can use the app sees the tick. The key of a row with an owner
                # is the login of the owner, so such a row shows by its id.
                row_name = f"row {row.id}" if is_owned else row.key
                account_id = row.owner_id or default_account.id
                start = Start(cls, row, account_id=account_id, row_name=row_name)
                await start.check_needs(session)
                if start.is_refused:
                    paths = [need.path for need in start.needs]
                    empty_needs.append({"id": row.id, "key": row_name, "needs": paths})
                    continue
                starts[row.id] = start
                if versioned_field:
                    value = row.read_value(versioned_field.name)
                    last_finish = (row.versions or {}).get(cls.kind, {})
                    if value and last_finish.get("value") == value:
                        saved_versions[row.id] = (value, last_finish["version"])
        up_to_date = []
        # Outside the session: ``is_unchanged`` can ask GitHub, and no transaction stays open
        # for that.
        for row_id, (value, version) in saved_versions.items():
            if await versioned_field.get_type(cls.records).is_unchanged(value, version):
                start = starts.pop(row_id)
                up_to_date.append({"id": row_id, "key": start.row_name, "version": version})
        async with step_session() as session:
            # A row can go while GitHub answers.
            row_ids = await session.scalars(
                select(cls.subject.id).where(cls.subject.id.in_(starts)).order_by(cls.subject.id)
            )
            listed = [starts[row_id].as_dict() for row_id in row_ids]
        return {"starts": listed, "empty_needs": empty_needs, "up_to_date": up_to_date}

    @classmethod
    async def dispatch(cls) -> None:
        # A tick has no run, so the step runs on a bare instance, which holds nothing.
        listed = await cls().list_tick_starts()
        started = await Start.start_for_trigger(listed["starts"], f"The tick of {cls.kind}")
        result = {
            "started": [
                {"id": start.row_id, "key": start.row_name, "run": start.run_id}
                for start in started
            ],
            "empty_needs": listed["empty_needs"],
            "up_to_date": listed["up_to_date"],
        }
        # The Schedules page reads this event in SQL, which reads only portable JSON.
        await engine.set_event(
            "rows", result, serialization_type=WorkflowSerializationFormat.PORTABLE
        )


class TimedWorkflow(ManifestWorkflow):
    """A workflow with a record and a ``time`` field in ``onSchedule``."""

    abstract = True

    # A timer starts its run once, so a failure that passes gets more attempts.
    @step(name="schedule.time", retries=4)
    async def list_timer_starts(
        self, row_id: int, time: datetime, account_id: str | None
    ) -> list[dict]:
        """The start on the row when its ``time`` field still holds ``time``, and else an
        empty list."""
        cls = type(self)
        async with step_session() as session:
            row = await session.get(cls.subject, row_id)
            # A write of another time sets its own timer. Python compares two times by their
            # instant.
            if not row or row.read_value(self.manifest.runs.time_field) != time:
                return []
            # A write with no account, such as one at the start of Druks, sets a timer with
            # none.
            account = await Account.get_for_run(session, account_id or row.owner_id)
            start = Start(cls, row, account_id=account.id)
            await start.check(session)
            return [start.as_dict()]

    @classmethod
    async def set_held_timers(cls, session: AsyncSession) -> int:
        """Give how many rows hold a time ahead, after each one has its timer."""
        table = cls.subject.__table__
        held = table.c[cls.manifest.runs.time_field]
        query = select(table.c.id, held).where(held > datetime.now(UTC))
        rows = (await session.execute(query)).all()
        for row_id, time in rows:
            await cls.subject.set_timer(session, cls.kind, row_id, time)
        return len(rows)


@engine.workflow(name=constants.TIMER_WORKFLOW)
async def run_timer(kind: str, row_id: int, time: str, account_id: str | None) -> None:
    workflow = registry.get_workflow(kind)
    # The files can change between the write and the time of the timer.
    if workflow and issubclass(workflow, TimedWorkflow):
        # A timer has no run, so the step runs on a bare instance, which holds nothing.
        listed = await workflow().list_timer_starts(
            row_id, datetime.fromisoformat(time), account_id
        )
        await Start.start_for_trigger(listed, f"The timer of {kind}")


async def set_held_timers(app: type[App]) -> None:
    """The ``on_startup`` of an App file."""
    # A row can hold its time from before the file named the field, and DBOS can lose its
    # timers. A timer set here has no account, because the row does not record who wrote the
    # time.
    async with step_session() as session:
        for workflow in app.manifest.workflows:
            if not workflow.record or not workflow.runs.time_field:
                continue
            count = await app.get_workflow(workflow.name).set_held_timers(session)
            logger.info(
                "%s.%s: %d rows hold a time ahead in %s, and each has its timer. A timer "
                "that Druks set at its start runs as the owner of the row, else as the "
                "default account.",
                app.name,
                workflow.name,
                count,
                workflow.runs.time_field,
            )
