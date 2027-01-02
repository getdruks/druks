"""What starts a run of a workflow of a manifest file. A ``Start`` is one run that a person, an
event, a change of a row, a schedule or another run asks for. An ``EventDelivery`` is one event
that Druks takes for the files: it saves rows, and it lists the starts that follow.

No checkpoint starts a run. A checkpoint lists its starts as plain JSON, as ``Start.as_dict``
gives them, and the body then starts each one, as ``Start.run_listed`` says."""

import copy
import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC
from typing import TYPE_CHECKING, Annotated, ClassVar, Self

import jinja2
import pydantic
from dbos import StepOptions
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.accounts.models import Account
from druks.apps import App
from druks.catalog import Catalog
from druks.chat.service import get_start_question, require_start_confirmation
from druks.durable import FatalError, engine
from druks.durable.engine import bound_session, step_session
from druks.durable.exceptions import DefinitionError
from druks.events.models import Event
from druks.exceptions import PermissionDenied
from druks.models import StoredSubject, snake_name
from druks.prompts.constants import TEMPLATE_ERRORS
from druks.prompts.resolver import TemplateTime, get_template_from_text
from druks.services.base import Connection
from druks.webhooks import WebhookEvent

from . import constants, python_types, schemas, spec
from .exceptions import RowNotReadError, RowRefusedError, StartRefusedError
from .models import Changes, EmptyNeed, RecordRow
from .spec import get_field_reads

if TYPE_CHECKING:
    from druks.workflows import Workflow

    from .workflow_body import ManifestWorkflow

logger = logging.getLogger(__name__)


async def get_definitions(release_id: str | None) -> registry.Definitions:
    """The definitions of the release that a run or a start names. A start from before it
    named its release, and one whose release Druks does not keep, get the current ones."""
    # The definitions make the classes of this module.
    from .definitions import Definitions  # noqa: PLC0415

    if release_id:
        try:
            async with step_session() as session:
                return await Definitions.of(session, release_id)
        except DefinitionError:
            logger.info("Druks does not keep the release %s any more.", release_id)
    return registry.get_definitions()


class BaseStart:
    """One start of ``listener``, the workflow of a file, with ``inputs``, as the account
    ``account_id``, or as the caller without one. ``subject`` is the identity of what the run
    is about, and ``key`` is how that shows itself. ``try_run`` gives the start the id of its
    run as ``run_id``, or else why there is no run as ``reason``."""

    # Each other error goes to the caller of ``try_run``.
    refusals: ClassVar[tuple[type[Exception], ...]] = (PermissionDenied,)
    subject: dict | None
    key: str | None

    def __init__(
        self,
        listener: "type[Workflow]",
        *,
        inputs: dict | None = None,
        account_id: str | None = None,
    ) -> None:
        self.listener = listener
        self.inputs = inputs or {}
        self.account_id = account_id
        self.reason: str | None = None
        self.run_id: str | None = None

    @property
    def is_refused(self) -> bool:
        # An empty reason is a reason.
        # ast-grep-ignore: rule-2
        return self.reason is not None

    async def try_run(self, **options) -> None:
        """Start the run with ``options`` of ``Workflow._start``, or refuse the start when an
        error of ``refusals`` stops it."""
        try:
            self.run_id = await self.listener._start(
                self.inputs,
                subject=self.subject,
                subject_key=self.key,
                account_id=self.account_id,
                **options,
            )
        except self.refusals as error:
            self.reason = str(error)


class Start(BaseStart):
    """One start of ``listener``, the workflow of an App file or a Workflow file, on ``row``, a
    row or a sign-in, or on no row. ``label`` is how a feed line names it. When empty needs are
    the reason that there is no run, ``needs`` holds them. ``listener`` is of the release
    ``definitions``, which the run keeps, also when a replay makes the start after someone saved
    a file. It is None for a start of ``from_dict`` whose workflow the files no longer have."""

    # An account that cannot use the workflow, and a chain of runs that is too long.
    refusals = (PermissionDenied, FatalError)
    listener: "type[ManifestWorkflow] | None"

    def __init__(
        self,
        listener: "type[ManifestWorkflow] | None",
        row: StoredSubject | Connection | None = None,
        *,
        inputs: dict | None = None,
        account_id: str | None = None,
        label: str | None = None,
    ) -> None:
        super().__init__(listener, inputs=inputs, account_id=account_id)
        self.definitions = registry.get_definitions()
        self._row = row
        self.row_id = row.id if row else None
        self.key = row.key if row else None
        self._label = label
        self.needs: list[EmptyNeed] = []
        # The id that the service of an event gives for the person of the run.
        self.actor: str | None = None
        # How the row shows on the Schedules page.
        self.name: str | None = None

    @classmethod
    async def from_dict(cls, held: dict) -> Self:
        """The start that ``as_dict`` gave as ``held``. It reads no row, so a replay makes the
        same starts when a row is gone."""
        kind = held["workflow"]
        definitions = await get_definitions(held.get("release"))
        with registry.pin(definitions):
            listener = registry.get_workflow(kind)
        start = cls(
            listener,
            inputs=held["inputs"],
            account_id=held["account"],
            label=held.get("label"),
        )
        start.definitions = definitions
        start.row_id = held["row"]
        start.key = held["key"]
        start.reason = held.get("reason")
        if not listener and not start.is_refused:
            start.reason = f"Druks has no workflow {kind} any more."
        start.actor = held.get("actor")
        start.name = held.get("name")
        return start

    def as_dict(self) -> dict:
        """The start as plain JSON, which a checkpoint keeps. A run that goes on with another
        version of Druks reads it, so its keys stay as they are."""
        held = {
            "workflow": self.listener.kind,
            "release": self.definitions.release_id,
            "row": self.row_id,
            "key": self.key,
            "inputs": self.inputs,
            "account": self.account_id,
            "label": self.label,
        }
        more = {"reason": self.reason, "actor": self.actor, "name": self.name}
        # An empty reason is a reason.
        # ast-grep-ignore: rule-2
        return held | {name: value for name, value in more.items() if value is not None}

    def as_answer(self) -> dict:
        """The start as the answer of an action names it: with its run, or with its row and
        its empty needs."""
        answer = {"workflow": self.listener.manifest.name}
        if self.is_refused:
            return answer | {"row": self.row_id, "needs": [need.path for need in self.needs]}
        return answer | {"run": self.run_id}

    @classmethod
    async def list_for_change(
        cls,
        session: AsyncSession,
        app: type[App],
        changed: Changes,
        *,
        new_row: tuple[str, int] | None = None,
    ) -> list[Self]:
        """What ``changed``, a change of rows of ``app``, starts, as
        ``Changes.list_listening_rows`` says: one start for each workflow on each row, with no
        input. Each start that an empty need refuses comes before the others. No workflow
        starts on ``new_row``, the row of an add."""
        starts = []
        for workflow, row_id in await changed.list_listening_rows(session, app):
            listener = app.get_workflow(workflow.name)
            # A tick or a run of an earlier App file does not have each workflow of this one.
            if not listener:
                continue
            row = await session.get(listener.subject, row_id)
            # Another transaction can remove a row that links to a changed row.
            if row and (workflow.record, row_id) != new_row:
                start = cls(listener, row)
                await start.check_needs(session)
                starts.append(start)
        return sorted(starts, key=lambda start: not start.is_refused)

    @property
    def row(self) -> StoredSubject | Connection | None:
        """The row of the start. Raises ``RowNotReadError`` for a start of ``from_dict`` on a
        row, because each of its needs would look empty, and its run would be on no row."""
        if self.row_id and not self._row:
            raise RowNotReadError(self.label)
        return self._row

    @property
    def label(self) -> str:
        if self._label:
            return self._label
        name = self.listener.manifest.name
        return f"{name} on row {self.row_id}" if self.row_id else name

    @property
    def line(self) -> str:
        """Why there is no run, as a feed or the log says it."""
        return f"{self.label}: {self.reason}"

    @property
    def subject(self) -> dict | None:
        if self.row_id:
            row_class = self.listener.subject
            return {
                "app": row_class.subject_app,
                "type": row_class.subject_type,
                "id": self.row_id,
            }

    async def check(self, session: AsyncSession, *, guest: str | None = None) -> None:
        """Take the inputs as ``ManifestWorkflow.check_start`` gives them, or refuse the start
        for the reason that it raises."""
        try:
            self.inputs = await self.listener.check_start(
                session, self.inputs, self.row, guest=guest
            )
        except StartRefusedError as error:
            self.reason, self.needs = str(error), error.needs

    async def check_needs(self, session: AsyncSession) -> None:
        """Refuse the start when a need is empty. A change of a row and a tick give no input, so
        there is nothing else to check."""
        try:
            # Druks starts the workflow for the row's own people, so no guest limits the read.
            await self.listener.check_needs(session, self.inputs, self.row, guest=None)
        except StartRefusedError as error:
            self.reason, self.needs = str(error), error.needs

    def as_actor(self, actor: str) -> Self:
        """This start as the person ``actor``, the id that the service of the event gives."""
        start = copy.copy(self)
        start.actor = actor
        return start

    async def try_run(self, **options) -> None:
        with registry.pin(self.definitions):
            await super().try_run(**options)

    async def run(self) -> str:
        """Start the run as the caller, a person who waits for the answer, and give its id.
        Whatever refuses the start goes to that person as an error."""
        self.run_id = await self.listener.start(self.inputs, subject=self.row)
        return self.run_id

    @classmethod
    async def run_listed(cls, listed: list[dict], *, is_called: bool = False) -> list[Self]:
        """Start each of ``listed``, the starts that a checkpoint holds, in their order, and
        give them all. A start that the checkpoint holds as refused stays refused. ``is_called``
        marks the starts of a ``uses`` step, which takes the outputs of their runs.

        Call it in a workflow body, or in the session of a delivery, and never in a ``@step``.
        In a body, DBOS records each start as a child of the run, so a replay finds the run and
        starts nothing again. In a delivery, the run enters the queue in the transaction of the
        delivery."""
        starts = [await cls.from_dict(held) for held in listed]
        for start in starts:
            if not start.is_refused:
                await start.try_run(actor=start.actor, is_called=is_called)
        return starts

    @classmethod
    async def run_for_trigger(cls, listed: list[dict], trigger: str) -> list[Self]:
        """Start ``listed`` for a tick, a timer or an event, and give the starts that started.
        ``trigger``, such as "The event site.pushed", names what started them, and ``report``
        tells of each one that did not start."""
        starts = await cls.run_listed(listed)
        refused = [start for start in starts if start.is_refused]

        async def report(session: AsyncSession) -> None:
            for start in refused:
                await start.report(session, trigger)

        if refused:
            await run_recorded("manifest.not_started", report)
        return [start for start in starts if not start.is_refused]

    async def report(self, session: AsyncSession, trigger: str) -> None:
        """Write why there is no run as one line: ``workflow.not_started`` in the feed of the
        row, or, with no row or on a sign-in, a line of the log that names ``trigger``."""
        row_class = self.listener and self.listener.subject
        if self.row_id and row_class and row_class is not Connection:
            # A row that is gone has no feed.
            if row := await session.get(row_class, self.row_id):
                await Event.announce(session, row, "workflow.not_started", {"summary": self.line})
        else:
            logger.info("%s did not start %s", trigger, self.line)


async def run_recorded(name: str, work: Callable[[AsyncSession], Awaitable]):
    """Run ``work`` with a session and give its answer. In a workflow body it is one
    checkpoint named ``name`` with a transaction of its own: its writes commit before
    the body goes on, and a replay does not run it again. Elsewhere, in a delivery or in
    a step, it runs in the session of the caller."""

    async def checkpoint():
        async with step_session() as session:
            return await work(session)

    if engine.get_workflow_id() and not engine.is_in_step():
        return await engine.run_step(StepOptions(name=name), checkpoint)
    async with bound_session() as session:
        return await work(session)


class EventDelivery:
    """One delivery of the event ``name`` with the values ``published``. ``event`` holds those
    that the event declares, and ``given`` is what the templates of the files read: ``event``,
    and the time of the delivery as ``now``."""

    def __init__(self, session: AsyncSession, name: str, published: dict) -> None:
        self.session = session
        self.name = name
        self.published = published
        self.event = self.read_event()
        self.given = {"event": self.event, "now": TemplateTime.now(UTC)}

    def read_event(self) -> dict:
        fields = registry.get_event(self.name).model_fields
        return {field: value for field, value in self.published.items() if field in fields}

    @staticmethod
    def is_dropped(published: dict) -> bool:
        """Whether Druks drops the event, because it is of a kind in ``DROPPED_EVENTS``."""
        return any(
            published.get(field) is value for field, value in constants.DROPPED_EVENTS.items()
        )

    @classmethod
    async def take(cls, session: AsyncSession, name: str, published: dict) -> list[dict]:
        """What ``list_starts`` gives for the event, as plain JSON. The event of a watcher names
        its sign-in in ``sign_in``."""
        if sign_in := published.get("sign_in"):
            connection = await Connection.get_or_none(sign_in)
            delivery = SignInDelivery(session, name, published, connection)
        else:
            delivery = cls(session, name, published)
        return [start.as_dict() for start in await delivery.list_starts()]

    @staticmethod
    def find_takers(
        event: str,
    ) -> "tuple[dict[type[App], list[spec.Record]], list[type[ManifestWorkflow]]]":
        """What takes the event ``event``: each app whose records save it, with these records, and
        each workflow of a file that it starts."""
        savers = {
            app: records
            for app in registry.app_registry.all()
            if app.has_app_file and (records := app.manifest.list_saving_records(event))
        }
        listeners = [
            listener
            for listener in registry.iter_workflows()
            if listener.manifest and event in listener.manifest.runs.on_event
        ]
        return savers, listeners

    async def list_starts(self) -> list[Start]:
        """Save one row for each record with ``saves``, in the order of the records of its
        file. Then list the starts of each workflow that takes the event, so a workflow finds
        the row that the same event saved."""
        savers, listeners = self.find_takers(self.name)
        starts = []
        for app, records in savers.items():
            if await self.can_save(app):
                for record in records:
                    starts += await self.save_row(app, record)
        for listener in listeners:
            if self.can_start(listener):
                starts += await self.list_listener_starts(listener)
        return starts

    async def can_save(self, app: type[App]) -> bool:
        return True

    def can_start(self, listener: "type[ManifestWorkflow]") -> bool:
        """Only the event of a sign-in starts a workflow on a sign-in."""
        return listener.subject is not Connection

    async def render(self, text: str, *, is_typed: bool):
        """What the template ``text`` of a file gives for the event."""
        # The environment of the templates holds the apps of the installation, so Druks
        # makes the template at each fill, after every app is loaded.
        return await get_template_from_text(text, is_typed=is_typed).render_async(**self.given)

    async def matches(self, entry: spec.OnEvent) -> bool:
        """Whether ``entry`` takes the event. It takes the event of a bot only with
        ``includeBots``. Then the event must meet the condition in ``when``."""
        if self.event.get("author_is_bot") and not entry.include_bots:
            return False
        if entry.when:
            value = await self.render(entry.when, is_typed=True)
            try:
                return pydantic.TypeAdapter(bool).validate_python(value)
            except pydantic.ValidationError as error:
                raise jinja2.TemplateRuntimeError("'when' did not give true or false.") from error
        return True

    async def fill_values(
        self, entries: list[spec.Field] | list[spec.Input], templates: dict[str, str]
    ) -> dict:
        """The fields or inputs that the event gives, by template or by name. Leave out a line
        that reads a field that the delivery lacks."""
        values = {}
        for entry in entries:
            if entry.name in templates:
                text = templates[entry.name]
                # The check refuses a read of a field that the event does not have.
                if get_field_reads(jinja2.Environment().parse(text), "event") <= self.event.keys():
                    values[entry.name] = await self.render(text, is_typed=entry.takes_typed_value)
            elif entry.takes_named_value(self.event):
                values[entry.name] = self.event[entry.name]
        return values

    async def list_listener_starts(self, listener: "type[ManifestWorkflow]") -> list[Start]:
        """The starts of ``listener``, a workflow with ``onEvent``. An ``actor`` that gives no id
        starts nothing. A ``when``, an ``actor`` or a ``subject`` that fails skips the workflow
        and gives one log line. An input whose template fails refuses the start on each row."""
        run = listener.manifest.runs.on_event[self.name]
        try:
            if not await self.matches(run):
                return []
            actors = await self.list_actors(run)
            if run.actor and not actors:
                return []
            subject = await self.read_subject(listener, run)
        except TEMPLATE_ERRORS as error:
            self.log_not_started(listener, python_types.get_line(error))
            return []
        rows = await self.find_rows(listener, run, subject)
        if not rows:
            return []
        try:
            values = await self.fill_inputs(listener, run)
        except TEMPLATE_ERRORS as error:
            starts = [Start(listener, row) for row in rows]
            for start in starts:
                start.reason = python_types.get_line(error)
            return starts
        starts = []
        for row in rows:
            starts += await self.list_row_starts(listener, row, values, actors)
        return starts

    def log_not_started(self, listener: "type[ManifestWorkflow]", reason: str) -> None:
        logger.info("The event %s did not start %s: %s", self.name, listener.manifest.name, reason)

    async def list_actors(self, run: spec.EventRun) -> list[str]:
        """The id of each person that ``actor`` gives, in the order of the list."""
        if not run.actor:
            return []
        ids = await self.render(run.actor, is_typed=True)
        if jinja2.is_undefined(ids) or python_types.is_empty(ids):
            return []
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
        return [str(actor) for actor in ids]

    async def read_subject(self, listener: "type[ManifestWorkflow]", run: spec.EventRun):
        """What names the rows of ``listener``: what ``subject`` gives or, without ``subject``,
        the value of the event with the name of the key. A workflow with no record has no key,
        and its ``subject`` gives a text."""
        record = listener.get_record()
        if run.subject:
            is_typed = bool(record and record.key_field.takes_typed_value)
            return await self.render(run.subject, is_typed=is_typed)
        if record:
            return self.event.get(record.key_field.name)

    async def find_rows(
        self, listener: "type[ManifestWorkflow]", run: spec.EventRun, subject
    ) -> list[StoredSubject | Connection | None]:
        """What ``listener`` starts on: each row whose key equals ``subject``, in the order of
        the ids, or None for a workflow with no record. A value that does not fit the key names
        no row, and gives a log line when the file wrote the template of it."""
        record = listener.get_record()
        if not record:
            return [None]
        if python_types.is_empty(subject):
            return []
        key = record.key_field
        try:
            value = pydantic.TypeAdapter(
                python_types.value_type(key, listener.records)
            ).validate_python(subject)
        except pydantic.ValidationError as error:
            if run.subject:
                self.log_not_started(listener, python_types.get_reasons(error))
            return []
        table = listener.subject.__table__
        rows = await self.session.scalars(
            select(listener.subject).where(table.c[key.name] == value).order_by(table.c.id)
        )
        return list(rows)

    async def fill_inputs(self, listener: "type[ManifestWorkflow]", run: spec.EventRun) -> dict:
        return await self.fill_values(listener.manifest.inputs, run.inputs)

    async def list_row_starts(
        self, listener: "type[ManifestWorkflow]", row, values: dict, actors: list[str]
    ) -> list[Start]:
        """The start of ``listener`` on ``row`` as the person of the delivery, or one start as
        each of ``actors``."""
        start = await self.make_start(listener, row, values)
        return [start.as_actor(actor) for actor in actors] or [start]

    async def make_start(self, listener: "type[ManifestWorkflow]", row, values: dict) -> Start:
        """The start with those of ``values`` that are inputs of ``listener``, after its check."""
        start = Start(listener, row, inputs=listener.take_inputs(values))
        await start.check(self.session)
        return start

    async def save_row(self, app: type[App], record: spec.Record) -> list[Start]:
        """Save one row of ``record``, a record of the App file of ``app``, and list what the row
        starts. A row with the key of the event takes the values that differ. Else Druks adds
        the row, and two deliveries with one new key make one row: the second one updates it. A
        row that ``read_row`` refuses saves nothing, starts nothing and gives one log line.

        A new row starts each workflow that runs ``onRecordAdd`` on the record, with the
        published values that have the names of its inputs. A new or changed row in the list
        of ``saves.in`` changes the owner row and starts no ``onRecordAdd`` run. Druks checks
        ``onRecordChange`` for both rows together."""
        model = getattr(sys.modules[f"{app.package}.manifest"], record.name)
        try:
            read = await self.read_row(model)
        except RowRefusedError as error:
            logger.info("The event %s saved no %s: %s", self.name, record.name, error)
            return []
        if not read:
            return []
        columns, identity = read
        added_id, saved = await self.write_row(model, columns, identity)
        list_name = record.saves.list_name
        if added_id and not list_name:
            row = await self.session.get(model, added_id)
            starts = []
            for workflow in app.manifest.list_add_workflows(record):
                values = {
                    entry.name: self.published[entry.name]
                    for entry in workflow.inputs
                    if entry.takes_named_value(self.published)
                }
                listener = app.get_workflow(workflow.name)
                starts.append(await self.make_start(listener, row, values))
            return starts
        if not saved:
            return []
        changed = Changes()
        if list_name:
            # A link can put a new row in the list of another row too. The event reports only
            # the row whose list it names.
            owner_name, _, field_name = list_name.partition(".")
            owner = model.records[owner_name]
            changed.add(owner, identity[owner.link_column], [field_name])
        changed.update(saved)
        return await Start.list_for_change(self.session, app, changed)

    async def write_row(
        self, model: type[RecordRow], columns: dict, identity: dict
    ) -> tuple[int | None, Changes]:
        return await model.save_columns(self.session, columns, identity, kept=None)

    async def read_row(self, model: type[RecordRow]) -> tuple[dict, dict] | None:
        """The columns of the row of ``model`` that the event gives, and those of them that
        find the row: its key and, with ``saves.in``, the link to its owner row. None when the
        record does not take the event.

        ``RowRefusedError`` when a template fails or ``when`` gives no boolean, when the key is
        empty, when a value does not fit its field, when a link names no row, and when the
        event names no owner row or more than one."""
        records = model.records
        record = model.record
        key = record.key_field
        save = record.saves.on_event[self.name]
        fields = [field for field in record.fields if field.takes_event_value(records)]
        owner = None
        if list_name := record.saves.list_name:
            owner = records[list_name.partition(".")[0]]
        try:
            if not await self.matches(save):
                return None
            values = await self.fill_values(fields, save.fields)
            if owner:
                owner_name, owner_field, owner_value = await self.read_owner(owner, save)
        except TEMPLATE_ERRORS as error:
            raise RowRefusedError(python_types.get_line(error)) from error
        if python_types.is_empty(values.get(key.name)):
            raise RowRefusedError(f"its key '{key.name}' is empty.")
        if owner and python_types.is_empty(owner_value):
            raise RowRefusedError(f"the value of '{owner_name}' for the owner row is empty.")
        types = {
            field.name: (python_types.value_type(field, records) | None, None)
            for field in fields
            if field.name in values
        }
        body_model = python_types.create_model(
            f"save_{snake_name(record.name)}", types, schemas.ManifestInput
        )
        try:
            values = body_model.model_validate(values).model_dump()
            values = await model.check_values(self.session, values)
            identity = {key.name: values[key.name]}
            if owner:
                value_type = pydantic.TypeAdapter(python_types.value_type(owner_field, records))
                identity[owner.link_column] = await model.get_model(owner.name).find_row_id(
                    self.session,
                    owner_name,
                    value_type.validate_python(owner_value),
                    field=owner_field,
                )
            # A link can write the owner column too. The list determines the owner.
            return await model.get_columns(self.session, values) | identity, identity
        except pydantic.ValidationError as error:
            raise RowRefusedError(python_types.get_reasons(error)) from error

    async def read_owner(self, owner: spec.Record, save: spec.EventSave) -> tuple:
        """How the event names the row of ``owner`` whose list takes the row: the name of the
        value as the file writes it, the field of ``owner`` that holds it, and the value.
        ``lookup`` names a field of the owner, as ``<Record>.<field>``, and gives its value in
        a template. Else the event gives the key of the owner by name."""
        if not save.lookup:
            key = owner.key_field
            return key.name, key, self.event.get(key.name)
        [(name, text)] = save.lookup.items()
        field = owner.fields_by_name[name.partition(".")[2]]
        return name, field, await self.render(text, is_typed=field.takes_typed_value)


class SignInDelivery(EventDelivery):
    """The delivery of an event of a watcher about ``connection``, the sign-in that it polled,
    or None when that sign-in is gone. Only the apps and the Workflow files that the person who
    signed in allows in Settings take it.

    Such an event starts only workflows on a sign-in, as that person. The input typed with the
    service takes the sign-in. The run is about one item of the sign-in: its key is what
    ``subject`` gives, or else the field that the Watcher file names in ``key``, and it shows
    itself by the field that the file names in ``title``. An event that names no key starts the
    run on the sign-in itself."""

    def __init__(
        self, session: AsyncSession, name: str, published: dict, connection: Connection | None
    ) -> None:
        super().__init__(session, name, published)
        self.connection = connection
        event_class = registry.get_event(name)
        # Only a Watcher file names the key and the title of the item of its event.
        self.emits = None if issubclass(event_class, WebhookEvent) else event_class.emits

    async def can_save(self, app: type[App]) -> bool:
        """A person lets an app save the items of a live sign-in of theirs, while the person
        can use the app."""
        return bool(
            self.connection
            and self.connection.row.is_live
            and app.name in self.connection.row.apps
            and await self.connection.row.account.can_use_app(app)
        )

    def can_start(self, listener: "type[ManifestWorkflow]") -> bool:
        if listener.subject is not Connection:
            logger.warning(
                "The event %s carries a sign-in. Druks skipped %s because other people "
                "can see its runs.",
                self.name,
                listener.kind,
            )
            return False
        return bool(self.connection and listener.get_file_name() in self.connection.row.apps)

    async def read_subject(self, listener: "type[ManifestWorkflow]", run: spec.EventRun):
        if self.names_item(run) and not run.subject:
            return self.event.get(self.emits.key)
        return await super().read_subject(listener, run)

    def names_item(self, run: spec.EventRun) -> bool:
        """Whether the run is about one item of the sign-in, and not about the sign-in."""
        return bool(run.subject or (self.emits and self.emits.key))

    async def find_rows(
        self, listener: "type[ManifestWorkflow]", run: spec.EventRun, subject
    ) -> list[StoredSubject | Connection | None]:
        if not self.names_item(run):
            return [self.connection]
        if python_types.is_empty(subject):
            self.log_not_started(listener, "it gives no key of an item.")
            return []
        return [Connection(self.connection.service, self.connection.row, str(subject))]

    async def fill_inputs(self, listener: "type[ManifestWorkflow]", run: spec.EventRun) -> dict:
        inputs = listener.manifest.inputs
        held = {
            entry.name: self.published["sign_in"]
            for entry in inputs
            if entry.type == self.connection.service.slug
        }
        others = [entry for entry in inputs if entry.name not in held]
        return await self.fill_values(others, run.inputs) | held

    async def list_row_starts(
        self, listener: "type[ManifestWorkflow]", row, values: dict, actors: list[str]
    ) -> list[Start]:
        start = await self.make_start(listener, row, values)
        start.account_id = self.connection.owner_id
        if row.item:
            title = self.emits.title and self.event.get(self.emits.title)
            if not python_types.is_empty(title):
                start.key = str(title)
        return [start]

    async def write_row(
        self, model: type[RecordRow], columns: dict, identity: dict
    ) -> tuple[int | None, Changes]:
        """A record with one ``user`` field also gets the person who signed in, if that field of
        the row is empty. With more than one, none of them says that it is that person."""
        users = [field.name for field in model.record.list_fields_of("user")]
        if len(users) != 1:
            return await super().write_row(model, columns, identity)
        [user] = users
        columns = columns | {user: self.connection.account_id}
        return await model.save_columns(self.session, columns, identity, kept=user)


class RequestedDelivery(EventDelivery):
    """The delivery of an event that the request of a chat's agent publishes, before the worker
    takes it. The request can be in ``web``, which has the records of the files and no class of
    an event, so the templates read each value that the request published."""

    def read_event(self) -> dict:
        return self.published

    async def require_confirmation(self) -> None:
        """Refuse the event until the person of the chat confirms what the files start for it,
        as ``Workflow.start`` does. The worker takes the event after the request ended, where
        no person can confirm. Druks asks for each workflow whose ``onEvent`` takes the event,
        and for each one that follows a row which the event saves. It reads no row, so it also
        asks when the event then finds or changes none."""
        if self.is_dropped(self.published):
            return
        catalog = await Catalog.current(self.session)
        changed = set()
        for app in catalog.apps.values():
            for record in app.manifest.list_saving_records(self.name) if app.manifest else []:
                if await self.can_match(record.saves.on_event[self.name]):
                    # A row in the list of an owner row changes that one too.
                    owner = record.saves.list_name.partition(".")[0]
                    changed |= {(app.name, record.name), (app.name, owner)}
        account = await Account.get_current(self.session)
        for workflow in catalog.workflows.values():
            if not workflow.manifest:
                continue
            runs = workflow.manifest.runs
            follows_row = (workflow.app, workflow.manifest.record) in changed and (
                runs.on_record_add or runs.on_record_change
            )
            entry = runs.on_event.get(self.name)
            if not follows_row and not (entry and await self.can_match(entry)):
                continue
            # Druks starts nothing for an account that cannot use the workflow.
            if not account or await account.can_use_workflow(workflow):
                question = get_start_question(workflow.label, workflow.description)
                await require_start_confirmation(self.session, question)

    async def can_match(self, entry: spec.OnEvent) -> bool:
        """``matches``, where a ``when`` that fails takes no event."""
        try:
            return await self.matches(entry)
        except TEMPLATE_ERRORS:
            return False
