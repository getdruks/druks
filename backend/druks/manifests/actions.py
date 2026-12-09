"""The actions that Druks makes for the records and the workflows of an App file, and
for each Workflow file. Each action is a route and a tool for agents, except a
repeat. The actions of an App file are under ``/api/<app>/actions``, and the start
and the repeat of a Workflow file are under ``/api/workflows``."""

import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from types import ModuleType
from typing import Annotated

import pydantic
from dbos import EnqueueOptions
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from githubkit.exception import RequestError, RequestFailed
from sqlalchemy import String, Table, cast, delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import models, registry
from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.apps import App
from druks.chat.enums import ConversationKind
from druks.chat.models import Conversation
from druks.core.apis.exceptions import RepositoryNotFoundError
from druks.core.services import Github
from druks.durable.constants import TASK_QUEUE
from druks.durable.engine import enqueue_in_transaction
from druks.mcp.server import get_tool_name
from druks.schedules.models import Schedule
from druks.schedules.service import apply_schedule
from druks.workflows import Workflow

from . import python_types, schemas, steps
from .exceptions import NotStarted


class Edit(pydantic.BaseModel):
    """The body of an edit. It refuses a field that is not editable. If the edit
    dropped that field, the caller would think that the edit wrote it."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True, extra="forbid")


class ListQuery(pydantic.BaseModel):
    """The query of a list. It refuses an argument that it does not name, such as a
    ``key`` for a record with no key field. If the list dropped it, the caller would read
    every row as the rows of that key."""

    model_config = pydantic.ConfigDict(extra="forbid")

    limit: int = pydantic.Field(50, ge=1, le=200, description="At most this many rows.")
    before: int | None = pydantic.Field(
        None,
        ge=1,
        description="Only the rows older than this id. Give the next_cursor of the last "
        "answer to read the next part.",
    )


def get_routes(app: type[App], manifest: schemas.App) -> APIRouter:
    """The actions of the App file of ``app``. A record that a workflow of the file works
    on has an add and a remove. A record with ``saves`` has no add, because only its
    events add rows. A record with an ``editable`` field has an edit. A workflow that
    runs ``onDemand`` has a start. Each record has a list. The actions on a row whose key
    is a sign-in are only for the person who signed in, as ``get_row`` says."""
    router = APIRouter(prefix="/actions")
    records = {record.name: record for record in manifest.records}
    subjects = {workflow.record for workflow in manifest.workflows}
    for record in manifest.records:
        if record.name in subjects and not record.saves:
            declare_add(router, app, record, manifest, records)
        if list_edit_entries(record, records):
            declare_edit(router, app, record, manifest, records)
        if record.name in subjects:
            declare_remove(router, app, record, manifest, records)
        declare_list(router, app, record, records)
    for workflow in manifest.workflows:
        if workflow.runs.on_demand:
            started = app.workflows.get(f"{app.name}.{workflow.name}")
            declare_start(router, app, started, workflow, records)
    return router


def get_workflow_routes() -> APIRouter:
    """The start of each Workflow file that runs ``onDemand``. A Workflow file belongs to
    no app, so each account that is signed in can start it."""
    router = APIRouter(prefix="/api")
    for started, manifest in list_workflow_files():
        declare_start(router, None, started, manifest, {})
    return router


def list_workflow_files() -> list[tuple[type[Workflow], schemas.Workflow]]:
    """Each Workflow file that runs ``onDemand``, with its class, by name. Its start, the
    Workflows page and the operations of ``core`` list the same files."""
    files = []
    for started in registry.workflow_registry.all():
        # A class of Python that names no app is in the registry too, and it has no file.
        manifest = vars(started).get("manifest")
        if manifest and manifest.runs.on_demand:
            files.append((started, manifest))
    return sorted(files, key=lambda file: file[1].name)


@dataclass(frozen=True)
class BodyEntry:
    """One value of the body of an add, an edit or a start. ``declaration`` is the part
    that types it: the field of the record that the value fills, or else the input. A
    form of a page shows the same values as the body, with the same names."""

    name: str
    declaration: schemas.Entry
    label: str
    help: str | None
    is_required: bool
    default: pydantic.JsonValue


def list_add_entries(
    record: schemas.Record, manifest: schemas.App, records: dict[str, schemas.Record]
) -> list[BodyEntry]:
    """The values of the body of the add of ``record``, in the order of the body: its
    key, then the inputs of each workflow that runs ``onRecordAdd`` on it, each name
    once. An input named like a field takes the type of the field. An input is required
    when one of these workflows requires it, and its default is the first that the file
    gives. An add makes one row, so it takes no rows of a record."""
    key = next((field for field in record.fields if field.key), None)
    inputs = [
        entry
        for workflow in manifest.workflows
        if workflow.record == record.name and workflow.runs.on_record_add
        for entry in workflow.inputs
    ]
    fields = {field.name: field for field in record.fields}
    entries = []
    if key:
        entries.append(BodyEntry(key.name, key, key.get_label(), key.help, True, None))
    for entry in inputs:
        declaration = fields.get(entry.name, entry)
        seen = any(each.name == entry.name for each in entries)
        if seen or (declaration.many and declaration.type in records):
            continue
        same_name = [other for other in inputs if other.name == entry.name]
        default = next(
            (other.default for other in same_name if "default" in other.model_fields_set), None
        )
        entries.append(
            BodyEntry(
                name=entry.name,
                declaration=declaration,
                label=entry.label or declaration.get_label(),
                help=entry.help or declaration.help,
                is_required=not all(other.optional for other in same_name),
                default=default,
            )
        )
    return entries


def list_edit_entries(
    record: schemas.Record, records: dict[str, schemas.Record]
) -> list[BodyEntry]:
    """The values of the body of the edit of ``record``: its ``editable`` fields, in the
    order of the file. Only a key is required. The rows that a ``many`` field lists are
    rows of their own, so the edit of the row that lists them does not write them."""
    return [
        BodyEntry(field.name, field, field.get_label(), field.help, field.key, None)
        for field in record.fields
        if field.editable and not (field.many and field.type in records)
    ]


def list_start_entries(
    workflow: schemas.AppWorkflow | schemas.Workflow, records: dict[str, schemas.Record]
) -> list[BodyEntry]:
    """The values of the body of the start of ``workflow``: its inputs, in the order of
    the file. An input that the call leaves out takes its ``default``. An input named
    like a field of the record is never required and takes no default, because the row
    has that field."""
    fields = records[workflow.record].fields if workflow.record else []
    field_names = {field.name for field in fields}
    entries = []
    for entry in workflow.inputs:
        declaration = schemas.find_declaration(entry, fields)
        optional = entry.optional or entry.name in field_names
        entries.append(
            BodyEntry(
                name=entry.name,
                declaration=declaration,
                label=entry.label or declaration.get_label(),
                help=entry.help or declaration.help,
                is_required=not optional,
                default=None if entry.name in field_names else entry.default,
            )
        )
    return entries


def get_body_field(entry: BodyEntry, records: dict[str, schemas.Record]) -> tuple:
    """The type and the default of ``entry`` in the body of an add or a start. A value
    that the call leaves out takes its ``default``, also when the value is required: the
    default gives it. A value that is not required takes an empty text as no value."""
    python_type = python_types.value_type(entry.declaration, records)
    default = ...
    if not entry.is_required:
        python_type = take_empty_as_none(python_type)
    # A default of 0 or false is a default.
    # ast-grep-ignore: rule-2
    if not entry.is_required or entry.default is not None:
        # Pydantic does not convert a default, and the file gives a time as a text.
        default = pydantic.TypeAdapter(python_type).validate_json(json.dumps(entry.default))
    if entry.help:
        python_type = Annotated[python_type, pydantic.Field(description=entry.help)]
    return python_type, default


def take_empty_as_none(python_type):
    """``python_type`` for a value that a body may leave out, which takes an empty text as
    no value. A form sends an empty text for a value that the person left empty."""
    return Annotated[
        python_type | None, pydantic.BeforeValidator(lambda value: None if value == "" else value)
    ]


def get_record_operation(action: str, record: schemas.Record) -> str:
    """The id of the operation ``action`` (add, edit, remove or list) of ``record``."""
    return f"{action}_{models.snake_name(record.name)}"


def get_start_operation(workflow: schemas.AppWorkflow | schemas.Workflow) -> str:
    """The id of the operation that starts ``workflow``."""
    # A Workflow file has hyphens in its name, and the name of a tool has none.
    return f"start_{workflow.name.replace('-', '_')}"


def get_repeat_operation(workflow: schemas.AppWorkflow | schemas.Workflow) -> str:
    """The id of the operation that repeats ``workflow`` on a cron."""
    return f"repeat_{workflow.name.replace('-', '_')}"


def get_start_tool(app: type[App] | None, workflow: schemas.AppWorkflow | schemas.Workflow) -> str:
    """The name of the agent tool that starts ``workflow``. A schedule calls it by this
    name. A Workflow file belongs to no app."""
    tags = [app.name] if app else []
    return get_tool_name(get_start_operation(workflow), tags, set(tags))


def declare_add(
    router: APIRouter,
    app: type[App],
    record: schemas.Record,
    manifest: schemas.App,
    records: dict[str, schemas.Record],
) -> None:
    """Declare on ``router`` the route that adds a row of ``record``. Its body is the key
    of the record and the inputs of each workflow that runs ``onRecordAdd`` on it. An
    input is required when one of these workflows requires it.

    The add starts one run of each of these workflows on the new row, in the order of
    the file, with the inputs that the workflow declares. A new row that joins the list
    of a row changes that row, and the add then starts the workflows that the change
    starts, as ``list_listeners`` says, but none on the new row. A workflow with an
    empty ``needs`` gets no run, and the add does not fail. The answer names each run
    that started, and each workflow that did not start with its row and its empty
    needs. The row and the runs are one transaction."""
    module = sys.modules[f"{app.package}.manifest"]
    table = getattr(module, record.name).__table__
    key = next((field for field in record.fields if field.key), None)
    listeners = [
        workflow
        for workflow in manifest.workflows
        if workflow.record == record.name and workflow.runs.on_record_add
    ]
    fields = {field.name: field for field in record.fields}
    entries = list_add_entries(record, manifest, records)
    declarations = {entry.name: entry.declaration for entry in entries}
    body = {entry.name: get_body_field(entry, records) for entry in entries}
    body_model = python_types.create_model(
        f"add_{models.snake_name(record.name)}", body, python_types.ManifestInput
    )
    links = [
        field
        for field in record.fields
        if field.type in records and not field.many and field.name in body
    ]

    async def add(values: body_model, session: SessionDep) -> dict:
        checked = await check_repositories(values.model_dump(), declarations)
        given = await check_sign_ins(checked, declarations)
        # An input that is no field goes to the runs and is not kept.
        row = {name: value for name, value in given.items() if name in fields}
        row |= await get_link_columns(session, module, table, links, records, row)
        try:
            async with session.begin_nested():
                row_id = await session.scalar(insert(table).values(row).returning(table.c.id))
        except IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                # A refusal names a sign-in as the person gave it, not by its id.
                f"A {record.name} with the key '{checked[key.name]}' exists. Give another key.",
            ) from error
        await set_timers(session, module, manifest.workflows, record, row_id=row_id, values=row)
        added = await session.get(getattr(module, record.name), row_id)
        started = []
        not_started = []
        for workflow in listeners:
            listener = app.workflows.get(f"{app.name}.{workflow.name}")
            try:
                # A workflow reads only its own inputs in the body.
                await check_start(session, listener, given, added)
            except NotStarted as error:
                if not error.needs:
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)
                    ) from error
                not_started.append({"workflow": workflow.name, "row": row_id, "needs": error.needs})
                continue
            run_id = await listener.start(given, subject=added)
            started.append({"workflow": workflow.name, "run": run_id})
        starts, change_not_started = await list_listeners(
            session,
            module,
            manifest.workflows,
            records,
            list_owners(records, record, added),
            new_row=(record.name, row_id),
        )
        started += await start_listeners(session, app, starts)
        not_started += change_not_started
        return {"id": added.id, "key": added.key, "started": started, "not_started": not_started}

    add.__doc__ = " ".join(filter(None, [f"Add a {record.name}.", record.description]))
    if listeners:
        add.__doc__ += f" The add starts: {', '.join(workflow.name for workflow in listeners)}."
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/add",
        add,
        methods=["POST"],
        status_code=status.HTTP_201_CREATED,
        operation_id=get_record_operation("add", record),
        tags=["agent"],
    )


def declare_edit(
    router: APIRouter,
    app: type[App],
    record: schemas.Record,
    manifest: schemas.App,
    records: dict[str, schemas.Record],
) -> None:
    """Declare on ``router`` the route that edits the ``editable`` fields of a row of
    ``record``, as ``list_edit_entries`` lists them. Each field of the body is optional.
    A field that the call leaves out keeps its value, and a field given as null or as an
    empty text becomes empty. A key cannot be empty.

    The edit writes only the fields whose value differs, and then starts the workflows
    that the change starts, as ``list_listeners`` says. The answer names each run that
    started, and each workflow that did not start with its row and its empty needs. The
    edit and the runs are one transaction."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    entries = list_edit_entries(record, records)
    body = {}
    for entry in entries:
        python_type = python_types.value_type(entry.declaration, records)
        if not entry.is_required:
            python_type = take_empty_as_none(python_type)
        body[entry.name] = (python_type, None)
    body_model = python_types.create_model(f"edit_{models.snake_name(record.name)}", body, Edit)
    declarations = {entry.name: entry.declaration for entry in entries}

    async def edit(row_id: int, values: body_model, session: SessionDep) -> dict:
        existing = await get_row(session, model, record, records, row_id)
        checked = await check_repositories(values.model_dump(exclude_unset=True), declarations)
        given = await check_sign_ins(checked, declarations)
        old_key = str(existing)
        try:
            async with session.begin_nested():
                changed = await update_row(
                    session,
                    module,
                    manifest.workflows,
                    record,
                    records,
                    row_id=row_id,
                    values=given,
                )
        except IntegrityError as error:
            key = next(field.name for field in record.fields if field.key)
            if key in given:
                conflict = (
                    f"A {record.name} with the key '{checked[key]}' exists. Give another key."
                )
            else:
                # The key of a listed record is unique only among the rows of one owner
                # row, so a move to the list of another row can find the key there.
                conflict = (
                    f"The list that the edit moves the {record.name} to has a "
                    f"{record.name} with the key '{old_key}'. Link another row, or give "
                    "another key."
                )
            raise HTTPException(status.HTTP_409_CONFLICT, conflict) from error
        starts, not_started = await list_listeners(
            session, module, manifest.workflows, records, changed
        )
        started = await start_listeners(session, app, starts)
        return {"id": row_id, "started": started, "not_started": not_started}

    edit.__doc__ = " ".join(filter(None, [f"Edit a {record.name}.", record.description]))
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/{{row_id}}/edit",
        edit,
        methods=["POST"],
        operation_id=get_record_operation("edit", record),
        tags=["agent"],
    )


def declare_remove(
    router: APIRouter,
    app: type[App],
    record: schemas.Record,
    manifest: schemas.App,
    records: dict[str, schemas.Record],
) -> None:
    """Declare on ``router`` the route that removes a row of ``record``. Postgres also
    deletes the rows that the row lists, and empties each link to the row. The remove
    first cancels the live runs of the row and of each row that Postgres deletes with
    it, and stops their repeats, which would fail at each call. DBOS cancels a run and
    deletes a schedule at once, outside the transaction of the delete, so a run stays
    cancelled and a repeat stopped when the delete fails.

    A removed row that a row lists changes that row, and the remove then starts the
    workflows that the change starts, as ``list_listeners`` says. A row that Postgres
    deletes or empties changes nothing. The answer names each run that started, and each
    workflow that did not start with its row and its empty needs."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)

    async def remove(row_id: int, session: SessionDep) -> dict:
        row = await get_row(session, model, record, records, row_id)
        owners = list_owners(records, record, row)
        removed = [(record, [row])]
        # The loop also reads each pair that it adds, so it reaches the rows that a
        # listed row lists.
        for owner, rows in removed:
            for name in {
                field.type for field in owner.fields if field.many and field.type in records
            }:
                listed = getattr(module, name)
                owner_link = listed.__table__.c[f"_{models.snake_name(owner.name)}_id"]
                listed_rows = (
                    await session.scalars(
                        select(listed).where(owner_link.in_([each.id for each in rows]))
                    )
                ).all()
                if listed_rows:
                    removed.append((records[name], listed_rows))
        for each, rows in removed:
            for workflow in app.workflows.all():
                if workflow.subject is getattr(module, each.name):
                    for removed_row in rows:
                        await workflow.cancel(
                            removed_row, failure=f"The {record.name} was removed."
                        )
            tools = [
                get_start_tool(app, workflow)
                for workflow in manifest.workflows
                if workflow.record == each.name and workflow.runs.on_demand
            ]
            row_ids = {removed_row.id for removed_row in rows}
            for tool in tools:
                for schedule in await Schedule.list_calling(session, tool):
                    if schedule.arguments.get("row_id") in row_ids:
                        await schedule.delete()
        await session.execute(delete(model.__table__).where(model.__table__.c.id == row_id))
        starts, not_started = await list_listeners(
            session, module, manifest.workflows, records, owners
        )
        started = await start_listeners(session, app, starts)
        return {"started": started, "not_started": not_started}

    remove.__doc__ = " ".join(filter(None, [f"Remove a {record.name}.", record.description]))
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/{{row_id}}",
        remove,
        methods=["DELETE"],
        operation_id=get_record_operation("remove", record),
        tags=["agent"],
    )


def declare_list(
    router: APIRouter, app: type[App], record: schemas.Record, records: dict[str, schemas.Record]
) -> None:
    """Declare on ``router`` the route that lists the rows of ``record``, newest first by
    id, and at most ``limit`` of them. ``before`` gives the rows older than a row, and
    the answer gives ``next_cursor`` while older rows are left, so a caller reads a big
    table part by part. A record with a key field takes ``key``, for the rows with that
    key, and ``search``, for the rows whose key holds a text. The key of a listed record
    is unique only among the rows of one owner row, so a key can give more than one row.

    A row holds its ``id``, its ``key``, the ``owner`` row that lists it, and its
    ``fields`` by name. A link holds the id and the key of the linked row. The rows that
    a ``many`` field lists are rows of their own, so the list of their record gives
    them. A markdown field is in a row only for a call with ``key``, because a page of
    long texts would be too long an answer.

    A row whose key is a sign-in is only for the person who signed in, as ``get_row``
    says, so the list gives only the rows of the caller, and nothing tells that another
    row exists. It shows the login of the sign-in, never its id, and takes no ``key`` and
    no ``search``: a person has one row for each sign-in."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    table = model.__table__
    key = next((field for field in record.fields if field.key), None)
    holds_a_sign_in = schemas.holds_a_sign_in(record, records)
    query_model = ListQuery
    if key and not holds_a_sign_in:
        query_model = pydantic.create_model(
            f"list_{models.snake_name(record.name)}",
            __base__=ListQuery,
            key=(
                python_types.value_type(key, records) | None,
                pydantic.Field(None, description="Only the rows with this key."),
            ),
            search=(
                str | None,
                pydantic.Field(
                    None, description="Only the rows whose key holds this text, in any case."
                ),
            ),
        )
    links = [field for field in record.fields if field.type in records and not field.many]
    owners = list(
        dict.fromkeys(
            owner.name
            for owner in records.values()
            for field in owner.fields
            if field.many and field.type == record.name
        )
    )

    async def list_rows(query: Annotated[query_model, Query()], session: SessionDep) -> dict:
        given = query.model_fields_set
        statement = select(table).order_by(table.c.id.desc()).limit(query.limit + 1)
        if holds_a_sign_in:
            statement = statement.where(model.owner_id == current_account_id.get())
        if query.before:
            statement = statement.where(table.c.id < query.before)
        if "key" in given:
            statement = statement.where(table.c[key.name] == query.key)
        if "search" in given:
            # No B-tree index finds a text inside a key, so a search reads the whole table,
            # about 100 ms on 100,000 rows. A trigram index would need the pg_trgm extension.
            statement = statement.where(
                cast(table.c[key.name], String).icontains(query.search, autoescape=True)
            )
        rows = (await session.execute(statement)).mappings().all()
        next_cursor = rows[query.limit - 1]["id"] if len(rows) > query.limit else None
        rows = rows[: query.limit]
        owner_links = {name: f"_{models.snake_name(name)}_id" for name in owners}
        keys = {
            name: await read_keys(session, module, records, name, ids)
            for name, ids in [
                *[(link.type, [row[link.name] for row in rows]) for link in links],
                *[(name, [row[column] for row in rows]) for name, column in owner_links.items()],
            ]
        }
        own_keys = {row["id"]: key and str(row[key.name]) for row in rows}
        if holds_a_sign_in:
            # The key column holds the id of the sign-in, and the row shows its login.
            signed_in = select(model).where(table.c.id.in_(own_keys))
            own_keys = {row.id: str(row) for row in await session.scalars(signed_in)}
        answered = []
        for row in rows:
            fields = {}
            for field in record.fields:
                if (field.many and field.type in records) or (
                    field.type == "markdown" and "key" not in given
                ):
                    continue
                value = row[field.name]
                if field.key:
                    value = own_keys[row["id"]]
                elif field.type in records:
                    value = value and {"id": value, "key": keys[field.type][value]}
                fields[field.name] = value
            # A listed row belongs to one row of one owner, as loader.declare_records says.
            owner = next(
                (
                    {"record": name, "id": row[column], "key": keys[name][row[column]]}
                    for name, column in owner_links.items()
                    if row[column]
                ),
                None,
            )
            answered.append(
                {
                    "id": row["id"],
                    "key": own_keys[row["id"]],
                    "owner": owner,
                    "fields": fields,
                }
            )
        return {"rows": answered, "next_cursor": next_cursor}

    list_rows.__doc__ = " ".join(
        filter(None, [f"List the rows of {record.name}.", record.description])
    )
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}",
        list_rows,
        methods=["GET"],
        operation_id=get_record_operation("list", record),
        tags=["agent"],
    )


async def read_keys(
    session: AsyncSession,
    module: ModuleType,
    records: dict[str, schemas.Record],
    name: str,
    row_ids: list[int | None],
) -> dict[int, str | None]:
    """The key of each row of the record ``name`` whose id is in ``row_ids``, by its id,
    as the row shows itself. A row of a record with no key field shows itself by its
    record and its id, so its key is None."""
    table = getattr(module, name).__table__
    row_ids = [row_id for row_id in row_ids if row_id]
    key = next((field.name for field in records[name].fields if field.key), None)
    if not key:
        return dict.fromkeys(row_ids)
    found = await session.execute(select(table.c.id, table.c[key]).where(table.c.id.in_(row_ids)))
    return {row_id: str(value) for row_id, value in found.all()}


def declare_start(
    router: APIRouter,
    app: type[App] | None,
    started: type[Workflow],
    workflow: schemas.AppWorkflow | schemas.Workflow,
    records: dict[str, schemas.Record],
) -> None:
    """Declare on ``router`` the route that starts a run of ``started``, the class of
    ``workflow``, on one row of its record when it has one. The text of the tool is the
    ``description`` of a Workflow file, and a workflow of an App file has none. The body
    holds the inputs of the workflow, as ``list_start_entries`` lists them. The start
    does not write an input to the row: the run does, in its first checkpoint.

    A ``needs`` of the workflow names an input or a field, also through a link, such as
    ``product.profile``. Before the start, Druks reads each one: the input of the call,
    or else the field of the row. When one is empty, the start is a 422 and no run
    starts. Druks gives ``started_at`` and ``since`` to the run, so a start does not
    read them. On a row with a going run of the workflow, the start answers a new run that
    waits behind it, and the new run replaces the run that waited before.

    Next to the start, Druks declares the repeat. It takes the same body with ``repeat``,
    a cron, and ``report_to``, a room, and saves a schedule that calls the start's tool
    with those inputs, and ``row_id`` on a row. It starts no run. Each call of the
    schedule goes through the start, which checks the ``needs``, the repositories and
    the sign-ins then. The runs report in ``report_to``, or else in a chat of their own.
    ``app`` is None for a Workflow file."""
    record = records[workflow.record] if workflow.record else None
    entries = list_start_entries(workflow, records)
    declarations = {entry.name: entry.declaration for entry in entries}
    body = {entry.name: get_body_field(entry, records) for entry in entries}
    body_model = python_types.create_model(
        f"start_{workflow.name}", body, python_types.ManifestInput
    )
    # A tool call with no arguments sends no body, so a start that requires no input
    # takes none.
    body_parameter = (
        Body()
        if any(default is ... for _, default in body.values())
        else Body(default_factory=body_model)
    )
    tool = get_start_tool(app, workflow)
    repeat_model = python_types.create_model(
        f"repeat_{workflow.name}",
        {**body, "repeat": (str, ...), "report_to": (str, "")},
        python_types.ManifestInput,
    )

    async def start_run(
        session: AsyncSession, values: pydantic.BaseModel, row: models.StoredSubject | None
    ) -> str:
        try:
            await check_start(session, started, values.model_dump(), row)
        except NotStarted as error:
            reason = str(error)
            if error.needs:
                names = ", ".join(f"'{need}'" for need in error.needs)
                reason = (
                    f"The workflow '{workflow.name}' cannot start, because these needs are "
                    f"empty: {names}. Give each a value in the call"
                    f"{' or in the row' if record else ''}, then start the workflow again."
                )
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, reason) from error
        checked = await check_repositories(values.model_dump(), declarations)
        given = await check_sign_ins(checked, declarations)
        return await started.start(given, subject=row)

    async def save_repeat(
        request: Request,
        session: AsyncSession,
        account: Account,
        values: pydantic.BaseModel,
        row: models.StoredSubject | None,
    ) -> str:
        arguments = values.model_dump(mode="json", exclude_none=True)
        cron = arguments.pop("repeat")
        room = arguments.pop("report_to")
        if row:
            arguments["row_id"] = row.id
        if room:
            (channel,) = [
                channel for channel in registry.channel_registry.all() if channel.has_room_messaging
            ]
            conversation = await channel.create_room_conversation(
                session, account.id, room=room, agent_id=None
            )
        else:
            conversation = Conversation(
                account_id=account.id,
                kind=ConversationKind.SCHEDULE,
                title=schemas.make_label(workflow.name),
            )
            session.add(conversation)
            await session.flush()
        schedule = await Schedule.create(
            session,
            account=account,
            conversation_id=conversation.id,
            tool=tool,
            arguments=arguments,
            cron=cron,
            tool_names=request.app.state.agent_tools.values(),
        )
        await apply_schedule(schedule)
        return schedule.id

    if record:

        async def start(
            row_id: int, values: Annotated[body_model, body_parameter], session: SessionDep
        ) -> str:
            row = await get_row(session, started.subject, record, records, row_id)
            return await start_run(session, values, row)

        async def repeat(
            row_id: int,
            values: repeat_model,
            request: Request,
            session: SessionDep,
            account: Account = Depends(current_account),
        ) -> str:
            row = await get_row(session, started.subject, record, records, row_id)
            return await save_repeat(request, session, account, values, row)

        path = f"/records/{models.snake_name(record.name)}/{{row_id}}/workflows/{workflow.name}"
    else:

        async def start(values: Annotated[body_model, body_parameter], session: SessionDep) -> str:
            return await start_run(session, values, None)

        async def repeat(
            values: repeat_model,
            request: Request,
            session: SessionDep,
            account: Account = Depends(current_account),
        ) -> str:
            return await save_repeat(request, session, account, values, None)

        path = f"/workflows/{workflow.name}"

    start.__doc__ = workflow.description or (
        f"Start {workflow.name} on a {record.name}." if record else f"Start {workflow.name}."
    )
    if workflow.inputs:
        start.__doc__ += f" Inputs: {', '.join(entry.name for entry in workflow.inputs)}."
    router.add_api_route(
        f"{path}/start",
        start,
        methods=["POST"],
        status_code=status.HTTP_202_ACCEPTED,
        operation_id=get_start_operation(workflow),
        tags=["agent"],
    )
    repeat.__doc__ = f"Repeat {workflow.name} on a cron, with the inputs of the call."
    router.add_api_route(
        f"{path}/repeat",
        repeat,
        methods=["POST"],
        status_code=status.HTTP_201_CREATED,
        operation_id=get_repeat_operation(workflow),
    )


async def check_start(
    session: AsyncSession,
    listener: type[Workflow],
    given: dict,
    row: models.StoredSubject | None,
) -> None:
    """Raise ``NotStarted`` when no run of ``listener``, the workflow of a file, can start
    on ``row`` with the inputs ``given``: a value does not fit its input, a link names no
    row, or a need is empty. Each start of a workflow of a file goes through this check."""
    try:
        values = listener._run_input_model.model_validate(given)
        needs = await list_empty_needs(
            session,
            # The class of a workflow of an App file is in the module of the tables of
            # its app. A Workflow file has no table, so the check reads nothing there.
            sys.modules[listener.__module__],
            listener.manifest,
            listener.records,
            values,
            row,
        )
    except pydantic.ValidationError as error:
        raise NotStarted(steps.get_reasons(error), []) from error
    except HTTPException as error:
        raise NotStarted(error.detail, []) from error
    if needs:
        raise NotStarted(f"empty needs {', '.join(needs)}", needs)


def is_empty_need(value) -> bool:
    """Whether a ``needs`` reads ``value`` as empty: no value, an empty text, an empty
    list or false. The number 0 is a value."""
    return not value and type(value) not in (int, float)


async def list_empty_needs(
    session: AsyncSession,
    module: ModuleType,
    workflow: schemas.AppWorkflow | schemas.Workflow,
    records: dict[str, schemas.Record],
    values: pydantic.BaseModel,
    row: models.StoredSubject | None,
) -> list[str]:
    """The ``needs`` of ``workflow`` that are empty for a start on ``row`` with the body
    ``values``, as ``is_empty_need`` says. Druks reads each need in the row that a link of
    the body names, or else in the body, or else in ``row``. A link of the body whose key
    names no row is a 422. ``module`` holds the tables of the records."""
    given = values.model_dump(exclude_none=True)
    record = records[workflow.record] if workflow.record else None
    fields = record.fields if record else []
    declarations = {
        entry.name: schemas.find_declaration(entry, fields) for entry in workflow.inputs
    }
    linked = {
        name: await get_linked_row_id(session, module, declaration, records, given[name])
        for name, declaration in declarations.items()
        if declaration.type in records and not declaration.many and name in given
    }

    async def read_field(owner: schemas.Record, row_id: int, path: list[str]):
        # A link holds the id of a linked row, so the read goes on in that row. A listed
        # record is no column: its rows link back to the row that lists them.
        for name in path:
            field = next(field for field in owner.fields if field.name == name)
            if field.many and field.type in records:
                listed = getattr(module, field.type).__table__
                owner_link = listed.c[f"_{models.snake_name(owner.name)}_id"]
                return (
                    await session.scalars(select(listed.c.id).where(owner_link == row_id))
                ).all()
            table = getattr(module, owner.name).__table__
            value = await session.scalar(select(table.c[name]).where(table.c.id == row_id))
            if field.type not in records or not value:
                return value
            owner, row_id = records[field.type], value
        return row_id

    empty = []
    for need in workflow.needs:
        first, *rest = need.split(".")
        if first in schemas.FACTS:
            continue
        value = None
        if first in linked:
            value = await read_field(records[declarations[first].type], linked[first], rest)
        elif first in given:
            value = given[first]
        elif row and any(field.name == first for field in fields):
            value = await read_field(record, row.id, [first, *rest])
        if is_empty_need(value):
            empty.append(need)
    return empty


async def update_row(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[schemas.AppWorkflow],
    record: schemas.Record,
    records: dict[str, schemas.Record],
    *,
    row_id: int,
    values: dict,
) -> list[tuple[str, int]]:
    """Write ``values``, by the names of the fields of ``record``, to its row with the id
    ``row_id``. A link gives the key of a row. Druks writes only the columns whose value
    differs, and sets the timers of the columns that it writes, as ``set_timers`` says.
    Give the rows that the write changed, each as the name of its record and its id: the
    row when a column differs, and also the rows that listed it before and list it now,
    when a link moves it to the list of another row."""
    table = getattr(module, record.name).__table__
    links = [field for field in record.fields if field.type in records and not field.many]
    columns = values | await get_link_columns(session, module, table, links, records, values)
    stored = (await session.execute(select(table).where(table.c.id == row_id))).mappings().one()
    # Python compares two times by their instant, and an int with a float by its value.
    differing = {name: value for name, value in columns.items() if value != stored[name]}
    changed = []
    if differing:
        await session.execute(update(table).where(table.c.id == row_id).values(differing))
        await set_timers(session, module, workflows, record, row_id=row_id, values=differing)
        changed.append((record.name, row_id))
        for link in links:
            owner_link = f"_{models.snake_name(link.type)}_id"
            if owner_link in differing:
                changed += [
                    (link.type, owner_id)
                    for owner_id in (stored[owner_link], differing[owner_link])
                    if owner_id
                ]
    return changed


async def set_timers(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[schemas.AppWorkflow],
    record: schemas.Record,
    *,
    row_id: int,
    values: dict,
) -> None:
    """Set a timer for each of ``workflows`` on ``record`` whose ``onSchedule`` names a
    ``time`` field of ``values``, when the row with the id ``row_id`` holds a time in the
    future there. ``values`` are the columns that Druks wrote to the row in the
    transaction of ``session``.

    The timer enters the queue in the transaction of ``session``, so a write that rolls
    back sets no timer. At the time, it runs the step ``schedule.time`` of its workflow,
    as the account that wrote the time, or with no account at the start of Druks, as
    ``steps.set_held_timers`` says. Its id is the workflow, the row and the instant,
    so the same time written twice sets one timer, which keeps the account that first
    wrote it. A time in the past sets no timer."""
    app = registry.get_app_name(module.__name__)
    table = getattr(module, record.name).__table__
    now = datetime.now(UTC)
    for workflow in workflows:
        schedule = workflow.runs.on_schedule
        # A write gives only the columns that it changes, and a cron is no column.
        if workflow.record == record.name and schedule in values:
            # Postgres keeps a time with no time zone in its own time zone. The timer
            # compares its time with the row, so it takes the time that the row holds.
            time = await session.scalar(select(table.c[schedule]).where(table.c.id == row_id))
            if time and time > now:
                instant = time.astimezone(UTC)
                kind = f"{app}.{workflow.name}"
                options: EnqueueOptions = {
                    "workflow_name": steps.TIMER_WORKFLOW,
                    "queue_name": TASK_QUEUE,
                    "workflow_id": f"{steps.TIMER_WORKFLOW}:{kind}:{row_id}:{instant.isoformat()}",
                    "delay_seconds": (instant - now).total_seconds(),
                }
                await enqueue_in_transaction(
                    session, options, kind, row_id, instant.isoformat(), current_account_id.get()
                )


def list_owners(
    records: dict[str, schemas.Record], record: schemas.Record, row: models.StoredSubject
) -> list[tuple[str, int]]:
    """The rows that list ``row``, a row of ``record``, each as the name of its record
    and its id."""
    owners = []
    for owner in records.values():
        if any(field.many and field.type == record.name for field in owner.fields):
            # A listed row belongs to one owner row, so the columns of the others are empty.
            owner_id = getattr(row, f"_{models.snake_name(owner.name)}_id")
            if owner_id:
                owners.append((owner.name, owner_id))
    return owners


async def list_listeners(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[schemas.AppWorkflow],
    records: dict[str, schemas.Record],
    changed: list[tuple[str, int]],
    *,
    new_row: tuple[str, int] | None = None,
) -> tuple[list[dict], list[dict]]:
    """The runs that a change of the rows ``changed`` starts. Each changed row is the
    name of its record and its id.

    A change of a row of the record R starts each of ``workflows`` that names R in
    ``onRecordChange``. A workflow on R starts on the changed row. A workflow on another
    record starts on each of its rows that link to the changed row: through a field
    typed with R, or through a ``many`` field that lists the changed row. A workflow
    starts at most once on a row, and no workflow starts on ``new_row``, the row of an
    add.

    Druks reads the ``needs`` of each start as the start action does, with no input.
    Give the starts, each the workflow and the id of its row, and the workflows that do
    not start, each with its row and its empty needs."""
    targets = {}
    for workflow in workflows:
        for name, row_id in changed:
            if name not in workflow.runs.on_record_change:
                continue
            if workflow.record == name:
                targets[workflow.name, row_id] = workflow
                continue
            listening = getattr(module, workflow.record).__table__
            changed_table = getattr(module, name).__table__
            for field in records[workflow.record].fields:
                if field.type == name:
                    if field.many:
                        # A listed row names the row that lists it.
                        owner_link = f"_{models.snake_name(workflow.record)}_id"
                        query = select(changed_table.c[owner_link]).where(
                            changed_table.c.id == row_id
                        )
                    else:
                        query = (
                            select(listening.c.id)
                            .where(listening.c[field.name] == row_id)
                            .order_by(listening.c.id)
                        )
                    for linking_id in (await session.scalars(query)).all():
                        if linking_id:
                            targets[workflow.name, linking_id] = workflow
    starts = []
    not_started = []
    for (name, row_id), workflow in targets.items():
        if (workflow.record, row_id) == new_row:
            continue
        row = await session.get(getattr(module, workflow.record), row_id)
        empty = await list_empty_needs(
            session, module, workflow, records, python_types.ManifestInput(), row
        )
        if empty:
            not_started.append({"workflow": name, "row": row_id, "needs": empty})
        else:
            starts.append({"workflow": name, "row": row_id})
    return starts, not_started


async def start_listeners(session: AsyncSession, app: type[App], starts: list[dict]) -> list[dict]:
    """Start a run of each of ``starts``, from ``list_listeners``, with no input, as the
    caller. Give each workflow with the id of its run."""
    started = []
    for entry in starts:
        listener = app.workflows.get(f"{app.name}.{entry['workflow']}")
        row = await session.get(listener.subject, entry["row"])
        started.append({"workflow": entry["workflow"], "run": await listener.start(subject=row)})
    return started


async def check_repositories(values: dict, declarations: dict[str, schemas.Entry]) -> dict:
    """``values`` with each repository that it gives as GitHub names it. ``declarations``
    gives the part that types each name. GitHub answers the name in its own case, and the
    new name of a renamed repository, so a row keeps the name that the events of GitHub
    carry. A repository that GitHub does not find is a 422, and each other answer of
    GitHub is a 502, so the action writes nothing and starts nothing."""
    checked = dict(values)
    for name, declaration in declarations.items():
        # The edit leaves out the fields that it does not change, and null empties one.
        if declaration.type != "repository" or not values.get(name):
            continue
        full_names = []
        for repo in values[name] if declaration.many else [values[name]]:
            try:
                full_names.append((await Github.get_repository(repo))["full_name"])
            except RepositoryNotFoundError as error:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
            except RequestFailed as error:
                raise HTTPException(
                    status.HTTP_502_BAD_GATEWAY,
                    f"GitHub answered the read of the repository '{repo}' with the status "
                    f"{error.response.status_code}. Try again later.",
                ) from error
            except RequestError as error:
                raise HTTPException(
                    status.HTTP_502_BAD_GATEWAY,
                    f"GitHub did not answer the read of the repository '{repo}'. Try again later.",
                ) from error
        checked[name] = full_names if declaration.many else full_names[0]
    return checked


async def check_sign_ins(values: dict, declarations: dict[str, schemas.Entry]) -> dict:
    """``values`` with the id of a sign-in in place of each value typed with a service.
    ``declarations`` gives the part that types each name. A person gives the login of one
    of their own sign-ins, so nobody names the sign-in of another person.
    A value that names none is a 422 that lists the sign-ins of the caller."""
    services = {service.slug: service for service in registry.service_registry.declared()}
    checked = dict(values)
    for name, declaration in declarations.items():
        service = services.get(declaration.type)
        # The edit leaves out the fields that it does not change.
        if not (service and values.get(name)):
            continue
        connections = await service.list_for_account(current_account_id.get())
        given = values[name].casefold()
        matched = [connection for connection in connections if connection.login.casefold() == given]
        if not matched:
            logins = ", ".join(connection.login for connection in connections if connection.login)
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"You have no sign-in to {service.slug} as '{values[name]}'. Connect it in "
                f"Settings, or give one of your sign-ins: {logins or 'none'}.",
            )
        checked[name] = matched[0].id
    return checked


async def get_row(
    session: AsyncSession,
    model: type[models.Model],
    record: schemas.Record,
    records: dict[str, schemas.Record],
    row_id: int,
):
    """The row of ``model`` with the id ``row_id``. An id that names no row is a 404. A
    row whose key is the sign-in of another person is a 404 too, so the answer does not
    tell that the row exists."""
    row = await session.get(model, row_id)
    if not row or (
        schemas.holds_a_sign_in(record, records) and row.owner_id != current_account_id.get()
    ):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Druks has no {record.name} with the id {row_id}. Give the id of a row.",
        )
    return row


async def get_link_columns(
    session: AsyncSession,
    module: ModuleType,
    table: Table,
    links: list[schemas.Field],
    records: dict[str, schemas.Record],
    row: dict,
) -> dict:
    """The columns that the links of ``row`` write. A link gives the key of a row, and
    its column takes the id of that row. A record that lists the linked record keeps
    its rows by the column ``_<record>_id``, so that column takes the id too."""
    columns = {}
    for link in [link for link in links if link.name in row]:
        row_id = None
        # An empty text is a key too, and it names no row.
        # ast-grep-ignore: rule-2
        if row[link.name] is not None:
            row_id = await get_linked_row_id(session, module, link, records, row[link.name])
        columns[link.name] = row_id
        owner_link = f"_{models.snake_name(link.type)}_id"
        if owner_link in table.c:
            columns[owner_link] = row_id
    return columns


async def get_linked_row_id(
    session: AsyncSession,
    module: ModuleType,
    link: schemas.Entry,
    records: dict[str, schemas.Record],
    key: str,
) -> int:
    """The id of the row of the record that ``link`` is typed with, and whose key is
    ``key``. A key that names no row or more than one row is a 422."""
    linked = getattr(module, link.type).__table__
    linked_key = next(field.name for field in records[link.type].fields if field.key)
    # The key of a listed record is unique only among the rows of one owner row, so a
    # key can name more than one row.
    row_ids = (
        await session.scalars(select(linked.c.id).where(linked.c[linked_key] == key).limit(2))
    ).all()
    if len(row_ids) != 1:
        found = "more than one row" if row_ids else "no row"
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"'{link.name}' gives the key '{key}', and it names {found} of "
            f"'{link.type}'. Give the key of one row.",
        )
    return row_ids[0]
