"""No checkpoint starts a run, because DBOS starts a run only from a workflow body. A
checkpoint lists its starts as plain JSON, and the body then starts each one."""

import copy
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC
from typing import TYPE_CHECKING, Annotated, Self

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
from druks.signals import every_signal
from druks.webhooks import WebhookEvent
from druks.workflows import current_workflow

from . import constants, python_types, schemas, spec
from .datastructures import Changes, EmptyNeed
from .exceptions import RowRefusedError, StartRefusedError
from .models import RecordRow
from .spec import get_field_reads

if TYPE_CHECKING:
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


class Start:
    """One run of ``workflow`` that something asks for. It runs as ``account_id``, or as the
    caller without one. ``key`` is how the row shows itself, and ``row_name`` how it shows on
    the Schedules page. ``actor`` is the id that the service of an event gives for the person
    of the run. ``reason`` says why there is no run. ``workflow`` is of the release
    ``definitions``, which the run keeps, and None when that release has no such workflow."""

    def __init__(
        self,
        workflow: "type[ManifestWorkflow] | None",
        row: StoredSubject | Connection | None = None,
        *,
        inputs: dict | None = None,
        account_id: str | None = None,
        label: str | None = None,
        key: str | None = None,
        actor: str | None = None,
        row_name: str | None = None,
        reason: str | None = None,
    ) -> None:
        self.workflow = workflow
        self.definitions = registry.get_definitions()
        self.row = row
        self.row_id = row.id if row else None
        self.key = row.key if row and not key else key
        self.inputs = inputs or {}
        self.account_id = account_id
        self._label = label
        self.actor = actor
        self.row_name = row_name
        self.reason = reason
        self.needs: list[EmptyNeed] = []
        self.run_id: str | None = None

    @classmethod
    async def from_dict(cls, held: dict) -> Self:
        kind = held["workflow"]
        definitions = await get_definitions(held.get("release"))
        with registry.pin(definitions):
            workflow = registry.get_workflow(kind)
        start = cls(
            workflow,
            inputs=held["inputs"],
            account_id=held["account"],
            label=held.get("label"),
            key=held["key"],
            actor=held.get("actor"),
            row_name=held.get("name"),
            reason=held.get("reason"),
        )
        start.definitions = definitions
        # No read of the row, so a replay makes the same starts after the row is gone.
        start.row_id = held["row"]
        if not workflow and not start.is_refused:
            start.reason = f"Druks has no workflow {kind} any more."
        return start

    def as_dict(self) -> dict:
        # Checkpoints keep these keys, and a new version of Druks reads them when it replays a
        # run.
        held = {
            "workflow": self.workflow.kind,
            "release": self.definitions.release_id,
            "row": self.row_id,
            "key": self.key,
            "inputs": self.inputs,
            "account": self.account_id,
            "label": self.label,
        }
        extras = {"reason": self.reason, "actor": self.actor, "name": self.row_name}
        # An empty reason is a reason.
        # ast-grep-ignore: rule-2
        return held | {name: value for name, value in extras.items() if value is not None}

    def as_answer(self) -> dict:
        answer = {"workflow": self.workflow.manifest.name}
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
        """One start, with no input, for each workflow that ``changed`` reaches, on the
        changed row or on each row of the workflow's record that links to it or lists it. The
        starts that an empty need refuses come first. No workflow starts on ``new_row``."""
        # A workflow starts once on a row that more than one change reaches.
        reached = {}
        for workflow in app.manifest.workflows:
            changed_rows = [
                key
                for key, names in changed.items()
                if not names.isdisjoint(workflow.runs.on_record_change)
            ]
            linking_ids = {}
            if other_rows := [key for key in changed_rows if key[0] != workflow.record]:
                model = RecordRow.get_class(app, workflow.record)
                linking_ids = await model.list_linking_ids(session, other_rows)
            for record_name, row_id in changed_rows:
                for reached_id in linking_ids.get((record_name, row_id), [row_id]):
                    reached[workflow.name, reached_id] = workflow
        starts = []
        for (_, row_id), workflow in reached.items():
            listener = app.get_workflow(workflow.name)
            # A tick or a run of an earlier App file does not have each workflow of this one.
            if not listener:
                continue
            row = await session.get(listener.subject, row_id)
            # Another transaction can remove a row that links to a changed row.
            if not row or (workflow.record, row_id) == new_row:
                continue
            start = cls(listener, row)
            await start.check_needs(session)
            starts.append(start)
        return sorted(starts, key=lambda start: not start.is_refused)

    @property
    def is_refused(self) -> bool:
        # An empty reason is a reason.
        # ast-grep-ignore: rule-2
        return self.reason is not None

    @property
    def label(self) -> str:
        if self._label:
            return self._label
        name = self.workflow.manifest.name
        return f"{name} on row {self.row_id}" if self.row_id else name

    @property
    def line(self) -> str:
        """Why there is no run, for a feed or the log."""
        return f"{self.label}: {self.reason}"

    @property
    def subject(self) -> dict | None:
        if self.row_id:
            row_class = self.workflow.subject
            return {
                "app": row_class.subject_app,
                "type": row_class.subject_type,
                "id": self.row_id,
            }

    async def check(self, session: AsyncSession, *, guest: str | None = None) -> None:
        try:
            self.inputs = await self.workflow.check_start(
                session, self.inputs, self.row, guest=guest
            )
        except StartRefusedError as error:
            self.reason, self.needs = str(error), error.needs

    async def check_needs(self, session: AsyncSession) -> None:
        # A change of a row and a tick give no input, so only the needs can refuse them.
        try:
            # Druks starts the workflow for the row's own people, so no guest limits the read.
            await self.workflow.check_needs(session, self.inputs, self.row, guest=None)
        except StartRefusedError as error:
            self.reason, self.needs = str(error), error.needs

    def as_actor(self, actor: str) -> Self:
        start = copy.copy(self)
        start.actor = actor
        return start

    async def start_run(self, inputs: dict) -> str:
        """Start the run as the caller, a person who waits for the answer. A refusal raises,
        and sets no ``reason``."""
        self.run_id = await self.workflow.start(inputs, subject=self.row)
        return self.run_id

    @classmethod
    async def start_listed(cls, listed: list[dict], *, is_called: bool = False) -> list[Self]:
        """Start each of ``listed`` in their order, and give them all, the refused ones too.
        ``is_called`` marks the starts of a ``uses`` step.

        Call it in a workflow body or in the session of a delivery, never in a ``@step``. In a
        body a replay starts nothing again. In a delivery each run enters the queue when the
        delivery commits."""
        starts = [await cls.from_dict(held) for held in listed]
        for start in starts:
            if start.is_refused:
                continue
            try:
                with registry.pin(start.definitions):
                    start.run_id = await start.workflow._start(
                        start.inputs,
                        subject=start.subject,
                        subject_key=start.key,
                        account_id=start.account_id,
                        actor=start.actor,
                        is_called=is_called,
                    )
            # An account that cannot use the workflow, and a chain of runs that is too long.
            except (PermissionDenied, FatalError) as error:
                start.reason = str(error)
        return starts

    @classmethod
    async def start_for_trigger(cls, listed: list[dict], trigger: str) -> list[Self]:
        """Give the starts that started, and report each other one. ``trigger``, such as
        "The event site.pushed", begins the log line of a start that has no feed."""
        starts = await cls.start_listed(listed)
        refused = [start for start in starts if start.is_refused]

        async def report_refused(session: AsyncSession) -> None:
            for start in refused:
                await start.report(session, trigger)

        if refused:
            await run_recorded("manifest.not_started", report_refused)
        return [start for start in starts if not start.is_refused]

    async def report(self, session: AsyncSession, trigger: str) -> None:
        row_class = self.workflow.subject if self.workflow else None
        if not self.row_id or row_class in (None, Connection):
            logger.info("%s did not start %s", trigger, self.line)
            return
        # A row that is gone has no feed.
        if row := await session.get(row_class, self.row_id):
            await Event.announce(session, row, "workflow.not_started", {"summary": self.line})


async def run_recorded(name: str, work: Callable[[AsyncSession], Awaitable]):
    """In a workflow body, ``work`` is one checkpoint named ``name`` with a transaction of
    its own, and a replay does not run it again. Elsewhere it runs in the session of the
    caller."""

    async def checkpoint():
        async with step_session() as session:
            return await work(session)

    if engine.get_workflow_id() and not engine.is_in_step():
        return await engine.run_step(StepOptions(name=name), checkpoint)
    async with bound_session() as session:
        return await work(session)


class EventDelivery:
    """One event that Druks takes for the files: it saves rows and lists what starts."""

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
    async def list_event_starts(
        cls, session: AsyncSession, name: str, published: dict
    ) -> list[dict]:
        if sign_in := published.get("sign_in"):
            connection = await Connection.get_or_none(sign_in)
            delivery = SignInDelivery(session, name, published, connection)
        else:
            delivery = cls(session, name, published)
        return [start.as_dict() for start in await delivery.list_starts()]

    @staticmethod
    def list_takers(
        event: str,
    ) -> "tuple[dict[type[App], list[spec.Record]], list[type[ManifestWorkflow]]]":
        savers = {}
        for app in registry.app_registry.all():
            if not app.has_app_file:
                continue
            if records := app.manifest.list_saving_records(event):
                savers[app] = records
        listeners = [
            listener
            for listener in registry.iter_workflows()
            if listener.manifest and event in listener.manifest.runs.on_event
        ]
        return savers, listeners

    async def list_starts(self) -> list[Start]:
        """Save the rows of the event, and list what it starts."""
        savers, listeners = self.list_takers(self.name)
        starts = []
        # The rows first, so that a workflow finds the row that this event saved.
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
        return listener.subject is not Connection

    async def render(self, text: str, *, is_typed: bool):
        # The environment of the templates holds the apps of the installation, so Druks
        # makes the template at each fill, after every app is loaded.
        return await get_template_from_text(text, is_typed=is_typed).render_async(**self.given)

    async def matches(self, entry: spec.OnEvent) -> bool:
        if self.event.get("author_is_bot") and not entry.include_bots:
            return False
        if not entry.when:
            return True
        value = await self.render(entry.when, is_typed=True)
        try:
            return pydantic.TypeAdapter(bool).validate_python(value)
        except pydantic.ValidationError as error:
            raise jinja2.TemplateRuntimeError("'when' did not give true or false.") from error

    async def fill_values(
        self, entries: list[spec.Field] | list[spec.Input], templates: dict[str, str]
    ) -> dict:
        values = {}
        for entry in entries:
            if entry.name in templates:
                text = templates[entry.name]
                fields_read = get_field_reads(jinja2.Environment().parse(text), "event")
                # A delivery can lack a field that the event declares. A line that reads it
                # gives no value.
                if fields_read <= self.event.keys():
                    values[entry.name] = await self.render(text, is_typed=entry.takes_typed_value)
            elif entry.takes_named_value(self.event):
                values[entry.name] = self.event[entry.name]
        return values

    async def list_listener_starts(self, listener: "type[ManifestWorkflow]") -> list[Start]:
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
            reason = python_types.get_line(error)
            return [Start(listener, row, reason=reason) for row in rows]
        starts = []
        for row in rows:
            starts += await self.list_row_starts(listener, row, values, actors)
        return starts

    def log_not_started(self, listener: "type[ManifestWorkflow]", reason: str) -> None:
        logger.info("The event %s did not start %s: %s", self.name, listener.manifest.name, reason)

    async def list_actors(self, run: spec.EventRun) -> list[str]:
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
        record = listener.get_record()
        if run.subject:
            # The key of a row has the type of its field. With no record, ``subject`` names an
            # item of a sign-in, whose key is a text.
            is_typed = bool(record and record.key_field.takes_typed_value)
            return await self.render(run.subject, is_typed=is_typed)
        if record:
            return self.event.get(record.key_field.name)

    async def find_rows(
        self, listener: "type[ManifestWorkflow]", run: spec.EventRun, subject
    ) -> list[StoredSubject | Connection | None]:
        """Each row whose key equals ``subject``, in the order of the ids, or ``[None]``, one
        start on no row, for a workflow with no record. A ``subject`` that does not fit the
        key names no row."""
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
        start = await self.make_start(listener, row, values)
        return [start.as_actor(actor) for actor in actors] or [start]

    async def make_start(self, listener: "type[ManifestWorkflow]", row, values: dict) -> Start:
        start = Start(listener, row, inputs=listener.take_inputs(values))
        await start.check(self.session)
        return start

    async def save_row(self, app: type[App], record: spec.Record) -> list[Start]:
        """Save one row of ``record``, and list what it starts. A new row starts the
        ``onRecordAdd`` workflows. A row in the list of ``saves.in`` starts none of them:
        Druks checks ``onRecordChange`` for it and its owner row together."""
        model = RecordRow.get_class(app, record.name)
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
        """The columns that the event gives, and those of them that find the row. None when
        the record does not take the event. Raises ``RowRefusedError`` for an event that it
        cannot save."""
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
                return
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
                identity[owner.link_column] = await model.get_model(owner.name).get_row_id(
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
        """The name that the file gives the value that finds the owner row, the field of
        ``owner`` that holds it, and the value."""
        if not save.lookup:
            key = owner.key_field
            return key.name, key, self.event.get(key.name)
        [(name, text)] = save.lookup.items()
        field = owner.fields_by_name[name.partition(".")[2]]
        return name, field, await self.render(text, is_typed=field.takes_typed_value)


class SignInDelivery(EventDelivery):
    """The delivery of an event of a watcher that polled a sign-in. ``connection`` is None when
    that sign-in is gone. A run is about one item of the sign-in when ``subject`` or the
    ``key`` of the Watcher file names one, and else about the sign-in."""

    def __init__(
        self, session: AsyncSession, name: str, published: dict, connection: Connection | None
    ) -> None:
        super().__init__(session, name, published)
        self.connection = connection
        event_class = registry.get_event(name)
        # Only a Watcher file names the key and the title of the item of its event.
        self.emits = None if issubclass(event_class, WebhookEvent) else event_class.emits

    async def can_save(self, app: type[App]) -> bool:
        if not self.connection:
            return False
        sign_in = self.connection.row
        return bool(
            sign_in.is_live and app.name in sign_in.apps and await sign_in.account.can_use_app(app)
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
        sign_ins = {
            entry.name: self.published["sign_in"]
            for entry in inputs
            if entry.type == self.connection.service.slug
        }
        others = [entry for entry in inputs if entry.name not in sign_ins]
        return await self.fill_values(others, run.inputs) | sign_ins

    async def list_row_starts(
        self, listener: "type[ManifestWorkflow]", row, values: dict, actors: list[str]
    ) -> list[Start]:
        key = None
        if row.item:
            title = self.emits.title and self.event.get(self.emits.title)
            if not python_types.is_empty(title):
                key = str(title)
        start = Start(
            listener,
            row,
            inputs=listener.take_inputs(values),
            account_id=self.connection.owner_id,
            key=key,
        )
        await start.check(self.session)
        return [start]

    async def write_row(
        self, model: type[RecordRow], columns: dict, identity: dict
    ) -> tuple[int | None, Changes]:
        users = [field.name for field in model.record.list_fields_of("user")]
        # With more than one ``user`` field, none of them says that it is the person who
        # signed in.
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


async def start_on_event(name: str, /, **published) -> None:
    """Save the rows of the event ``name``, and start its workflows. It gets every signal, and
    takes those that the files name."""
    if EventDelivery.is_dropped(published):
        return
    definitions = registry.get_definitions()
    run = current_workflow.get(None)
    # A replay must find the same checkpoints, so the release of the run decides here.
    if run and not engine.is_in_step():
        definitions = await get_definitions(run._release_id)
    if not definitions.takes(name):
        return
    # A watcher publishes in the body of its run. Any other signal has one session for its
    # delivery, whose rows and runs hold only when it commits.
    listed = await run_recorded(
        f"{name}.rows", lambda session: EventDelivery.list_event_starts(session, name, published)
    )
    await Start.start_for_trigger(listed, f"The event {name}")


every_signal.connect(start_on_event, weak=False)
