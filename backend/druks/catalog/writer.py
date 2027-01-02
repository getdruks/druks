"""Describes what this process loaded, and keeps it as the catalog of a release."""

import inspect
import json
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime
from uuid import UUID

from blinker.base import default_namespace
from fastapi import FastAPI
from pydantic import BaseModel
from pydantic_core import to_jsonable_python
from sqlalchemy import Column, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.apps import App
from druks.apps import settings as app_settings
from druks.apps.exceptions import SettingsDeclarationError
from druks.durable.datastructures import Subject
from druks.durable.engine import list_tasks
from druks.manifests import spec
from druks.mcp.server import get_tools, list_tool_routes
from druks.models import StoredSubject, snake_name
from druks.services.base import Connection
from druks.services.base import ScopedService as ServiceDeclaration
from druks.webhooks import WebhookEvent
from druks.workflows import Workflow

from . import records
from .enums import MadeWith
from .exceptions import ReleaseMovedError, SubjectOwnerError
from .models import CatalogRecord, Installation, Release
from .reader import get_stamp

# What an input declares for a field of each type. A description can be longer than a
# ``text`` holds, and then no run starts, so a text is ``markdown``. An ``ask`` takes no
# list of ``markdown``, so a list of texts stays ``text``.
INPUT_TYPES = {
    str: {"type": "markdown", "many": False},
    list[str]: {"type": "text", "many": True},
    int: {"type": "number", "many": False},
    float: {"type": "number", "many": False},
    bool: {"type": "boolean", "many": False},
    datetime: {"type": "time", "many": False},
}
INPUT_TYPES |= {python_type | None: declaration for python_type, declaration in INPUT_TYPES.items()}


def describe_settings(model: type[BaseModel] | None) -> Iterator[records.SettingsField]:
    for name, field in model.model_fields.items() if model else ():
        kind = app_settings.field_kind(field)
        controller, targets = app_settings.field_visibility(field)
        default = None
        if kind != "secret" and not field.is_required():
            try:
                default = to_jsonable_python(field.get_default(call_default_factory=True))
            except ValueError as error:
                raise SettingsDeclarationError(
                    f"{model.__module__}.{model.__qualname__}: the settings page cannot show the "
                    f"default of {name!r}: {error}. Give a default that is JSON, or a "
                    "default_factory that takes no argument."
                ) from error
        yield records.SettingsField(
            name=name,
            label=field.title or name,
            help=field.description or "",
            type=kind,
            default=default,
            choices=app_settings.field_choices(field),
            choice_details=app_settings.validate_field_choice_details(field),
            section=app_settings.field_section(field),
            visible_when_field=controller,
            visible_when_values=targets,
            multiline=app_settings.field_multiline(field),
            has_live_choices=bool(app_settings.field_live_choices(field)),
        )


def describe_scopes(owner: type[App] | type[Workflow]) -> Iterator[records.ScopedService]:
    for name, declared in vars(owner).items():
        # ast-grep-ignore: rule-3 -- A class can hold any value.
        if isinstance(declared, ServiceDeclaration):
            yield records.ScopedService(
                name=name,
                service=declared.service.slug,
                scopes=declared.scopes,
                is_allowed_by_person=declared.is_allowed_by_person,
                is_shared=declared.is_shared,
            )


def describe_apps() -> Iterator[records.Record]:
    """The record of each app, of its pages, and of its operations."""
    used_by = {
        service.slug: service.list_used_by() for service in registry.service_registry.declared()
    }
    for app in registry.iter_apps():
        tables = {}
        if app.has_app_file:
            tables = {
                record.name: f"{app.table_prefix}{snake_name(record.name)}"
                for record in app.manifest.records
            }
        yield records.AppRecord(
            name=app.name,
            title=app.title,
            icon=app.icon,
            description=app.description,
            builtin=app.builtin,
            has_app_file=app.has_app_file,
            has_frontend=bool(app.frontend_dist()),
            navigation=[page.name for page in app.navigation_pages()],
            guest_operations=app.guest_operations if app.has_app_file else (),
            settings=describe_settings(app.settings_model),
            services=describe_scopes(app),
            used_services=[slug for slug, names in used_by.items() if app.name in names],
            manifest=app.manifest if app.has_app_file else None,
            tables=tables,
        )
        # One count gives the order of the pages of every app, so each app counts its own.
        for order, page in enumerate(sorted(app.pages(), key=lambda page: page.order)):
            yield records.PageRecord(
                app=app.name,
                name=page.name,
                label=page.label,
                route=page.route,
                parent=page.parent.name if page.parent else None,
                order=order,
                subject_type=page.subject_type,
            )
        for operation in app.operations().values():
            yield records.OperationRecord(app=app.name, **operation.model_dump())


def describe_workflows() -> Iterator[records.Record]:
    """The record of each workflow, and of each watcher that polls."""
    for workflow in registry.iter_workflows():
        subject = workflow.subject
        yield records.WorkflowRecord(
            kind=workflow.kind,
            app=workflow.app,
            label=workflow.get_label(),
            description=workflow.manifest and workflow.manifest.description or "",
            subject_app=subject.subject_app if subject else None,
            subject_type=subject.subject_type if subject else None,
            subject_label=workflow.get_subject_label(),
            is_manifest=workflow.is_of_file,
            is_watcher=bool(workflow.watcher),
            every=workflow.every,
            has_dispatch=bool(workflow.dispatch),
            settings=describe_settings(workflow.Settings),
            services=describe_scopes(workflow),
            manifest=workflow.manifest,
            givers=describe_givers(workflow),
            text_answers=workflow.text_answers if workflow.manifest else (),
            digest=workflow._fingerprint,
        )
        if watcher := workflow.watcher:
            yield records.WatcherRecord(
                name=watcher.name,
                kind=workflow.kind,
                service=watcher.watches,
                emits=watcher.emits.name,
                every=watcher.runs.on_schedule,
                manifest=watcher,
            )


def describe_givers(workflow: type[Workflow]) -> tuple[spec.Entry, ...]:
    # A giver is a field or an output. A reader needs only what the two share.
    shared = set(spec.Entry.model_fields)
    return tuple(
        spec.Entry.model_validate(
            giver.model_dump(by_alias=True, exclude_unset=True, include=shared)
        )
        for giver in (workflow.givers if workflow.manifest else ())
    )


def get_owner(subject: type[Subject] | type[StoredSubject]) -> records.Owner:
    """Who owns a subject of Python, as ``owner_id`` of its class says. Refuses a class whose
    rule a query on its table cannot repeat."""
    if issubclass(subject, Connection):
        return records.Owner(rule="sign_in", column=None)
    if issubclass(subject, StoredSubject):
        for rule in ("is_visible_to", "is_owned_by"):
            own = inspect.getattr_static(subject, rule)
            if own is not inspect.getattr_static(StoredSubject, rule):
                raise SubjectOwnerError(
                    subject.__module__,
                    subject.__name__,
                    f"with its own {rule}. Activity reads only the owner_id of a row, so it "
                    f"would show rows that {rule} hides. Remove {rule}, and map owner_id to a "
                    "column to show each row to one account.",
                )
    owner = subject.owner_id
    # A mapped attribute has no truth value.
    # ast-grep-ignore: rule-2
    if owner is None:
        return records.Owner(rule="shared")
    columns = getattr(getattr(owner, "property", None), "columns", None)
    # ast-grep-ignore: rule-3 -- An app can map ``owner_id`` to any SQL expression.
    if columns and isinstance(columns[0], Column):
        return records.Owner(rule="column", column=columns[0].name)
    if issubclass(subject, StoredSubject):
        reason = (
            "with an owner_id that is no column of its table. Druks lists the rows of an "
            "account by that column. Map owner_id to a column, or remove it."
        )
    else:
        reason = (
            "with an owner_id, but a Subject has no table where Druks can look up the owner. "
            "Remove owner_id, or keep the owner in a column of a StoredSubject."
        )
    raise SubjectOwnerError(subject.__module__, subject.__name__, reason)


def describe_table(subject: type[Subject] | type[StoredSubject]) -> dict[str, str | None]:
    """The table of a subject of Python and its key column, as fields of the record."""
    if not issubclass(subject, StoredSubject):
        return {"table": None}
    [key] = subject.id.property.columns
    id_types = {int: "integer", UUID: "uuid"}
    return {
        "table": subject.__tablename__,
        "id_column": key.name,
        "id_type": id_types.get(key.type.python_type, "text"),
    }


def describe_subjects() -> Iterator[records.SubjectRecord]:
    """The record of each record of an App file, and of each other subject that a workflow
    declares."""
    described = set()
    for app in registry.iter_apps():
        if not app.has_app_file:
            continue
        declared = {record.name: record for record in app.manifest.records}
        for record in app.manifest.records:
            owner = records.Owner(rule="shared")
            if record.holds_a_sign_in(declared):
                owner = records.Owner(rule="sign_in", column=record.key_field.name)
            subject_type = snake_name(record.name)
            described.add((app.name, subject_type))
            yield records.SubjectRecord(
                app=app.name,
                subject_type=subject_type,
                table=f"{app.table_prefix}{subject_type}",
                owner=owner,
                has_page=record.name in app.manifest.records_with_pages,
            )
    for workflow in registry.iter_workflows():
        subject = workflow.subject
        if not subject or (subject.subject_app, subject.subject_type) in described:
            continue
        described.add((subject.subject_app, subject.subject_type))
        yield records.SubjectRecord(
            app=subject.subject_app,
            subject_type=subject.subject_type,
            owner=get_owner(subject),
            has_page=True,
            **describe_table(subject),
        )


def describe_services() -> Iterator[records.ServiceRecord]:
    for service in registry.service_registry.declared():
        yield service.describe()


def get_event_service(event: type[WebhookEvent]) -> str | None:
    """The slug of the service whose package defines ``event``. An event that several
    services publish, such as ``ticket.created``, has none."""
    for service in registry.service_registry.declared():
        package = service.__module__.rpartition(".")[0]
        if f"{event.__module__}.".startswith(f"{package}."):
            return service.slug


def describe_events() -> Iterator[records.EventRecord]:
    places = Counter()
    for name, event in registry.iter_events().items():
        if issubclass(event, WebhookEvent):
            source, service = "webhook", get_event_service(event)
            # A delivery can leave a field empty, and Druks gives no empty value to a start.
            inputs = [
                records.EventInput(name=field_name, optional=True, **INPUT_TYPES[field.annotation])
                for field_name, field in event.model_fields.items()
                if field.annotation in INPUT_TYPES
            ]
        else:
            source, service = "watcher", event.watches
            inputs = [
                records.EventInput(name=field.name, type=field.type, many=field.many, optional=True)
                for field in event.emits.fields
            ]
        yield records.EventRecord(
            name=name,
            label=event.event_label or None,
            service=service,
            inputs=inputs,
            source=source,
            order=places[event.__module__],
        )
        places[event.__module__] += 1


def describe_listeners() -> Iterator[tuple[str, records.Listener]]:
    """Each event that something of the installation takes, with what takes it."""
    for app in registry.iter_apps():
        for name in default_namespace:
            for receiver in default_namespace[name].receivers_for(name):
                if f"{receiver.__module__}.".startswith(f"{app.package}."):
                    yield name, records.Listener(kind="App", name=app.name, label=None)
        if app.has_app_file:
            holders = [
                (workflow.runs, workflow.get_label()) for workflow in app.manifest.workflows
            ] + [
                (record.saves, record.get_label_plural())
                for record in app.manifest.records
                if record.saves
            ]
            for holder, label in holders:
                for name in holder.on_event:
                    yield name, records.Listener(kind="App", name=app.name, label=label)
    for workflow in registry.workflow_registry.all():
        if workflow.manifest:
            for name in workflow.manifest.runs.on_event:
                yield name, records.Listener(kind="Workflow", name=workflow.kind, label=None)


def describe_tools(api: FastAPI) -> Iterator[records.ToolRecord]:
    """The record of each tool of ``api``. Two tools of one name are refused."""
    tools = get_tools(api)
    commands = {tool: command for command, tool in tools.commands.items()}
    for name, (_, app) in list_tool_routes(api).items():
        parameters = tools.by_name[name].parameters
        if "$defs" in parameters:
            # FastMCP collects them in a set, so each process has them in another order.
            parameters = {**parameters, "$defs": dict(sorted(parameters["$defs"].items()))}
        yield records.ToolRecord(
            name=name,
            app=app,
            parameters=parameters,
            command=commands.get(name),
        )


def describe_agents() -> Iterator[records.Record]:
    """The record of each instruction and of each Bot."""
    for instruction in registry.iter_instructions():
        yield records.InstructionRecord(
            id=instruction.id,
            app=instruction.app,
            name=instruction.name,
            description=instruction.description,
            timeout=instruction.timeout,
        )
    for bot in registry.iter_bots():
        yield records.BotRecord(
            id=bot.id,
            app=bot.app,
            access=bot.access,
            name=bot.name,
            description=bot.description,
            timeout=bot.timeout,
            user_tools=bot.user_tools,
            admin_tools=bot.admin_tools,
        )


def describe(api: FastAPI) -> list[records.Record]:
    """A record of each thing that this process loaded, where ``api`` is the API that it
    assembled. Raises the error of a declaration that Druks refuses."""
    subscriptions = {
        # Two subscribers of one app are one listener.
        (event, listener): records.SubscriptionRecord(event=event, listener=listener)
        for event, listener in describe_listeners()
    }
    for error in registry.get_definitions().failures.values():
        raise error
    return [
        *describe_apps(),
        *describe_workflows(),
        *describe_subjects(),
        *describe_services(),
        *describe_events(),
        *subscriptions.values(),
        *describe_tools(api),
        *describe_agents(),
        *(
            records.TaskRecord(name=name, every=every, app=name.partition(".")[0])
            for name, every in list_tasks()
        ),
        *(
            records.BrowserSessionRecord(app=session.app, name=session.name, site=session.site)
            for session in registry.iter_browser_sessions()
        ),
    ]


def dump(described: Iterable[records.Record]) -> list[dict]:
    """``described`` as the rows of a catalog, which another process can read."""
    return [
        {"kind": record.record_kind, "name": record.key, "record": record.model_dump(mode="json")}
        for record in described
    ]


async def install(session: AsyncSession, api: FastAPI) -> Release:
    """Make what this process loaded the current release, and return it. The release stays
    when it has the same files and declares the same already. A release that another build or
    another druks.toml described gets the records of this one beside its own. Raise
    ``ReleaseMovedError`` when someone installed a release after this process read its files."""
    rows = dump(describe(api))
    definitions = registry.get_definitions()
    loaded = definitions.files
    current = await Installation.lock(session)
    release = current and await session.get(Release, current)
    if release and release.files_digest == loaded.digest:
        stored = await session.execute(
            select(CatalogRecord.kind, CatalogRecord.name, CatalogRecord.record).where(
                CatalogRecord.release_id == current, CatalogRecord.stamp == get_stamp()
            )
        )
        # As text, because two dicts are equal in any order of their keys, and the order that
        # an author wrote is part of what a person sees.
        known = {(kind, name): json.dumps(record) for kind, name, record in stored}
        if not known:
            await CatalogRecord.write(session, current, get_stamp(), rows)
        if not known or known == {
            (row["kind"], row["name"]): json.dumps(row["record"]) for row in rows
        }:
            definitions.release_id = current
            return release
    elif loaded.release_id and loaded.release_id != current:
        raise ReleaseMovedError(loaded.release_id)
    release = await Release.install(session, loaded, parent=current, made_with=MadeWith.BOOT)
    await CatalogRecord.write(session, release.id, get_stamp(), rows)
    definitions.release_id = release.id
    return release
