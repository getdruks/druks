"""The actions that Druks makes for the records and the workflows of an App file, and
for each Workflow file. Each action is a route and a tool for agents. The actions of an
App file are under ``/api/<app>/actions``, and the start of a Workflow file is under
``/api/workflows``."""

import json
import sys
from collections import abc
from datetime import UTC, datetime
from types import ModuleType
from typing import Annotated

import pydantic
from dbos import EnqueueOptions
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from githubkit.exception import RequestError, RequestFailed
from psycopg.errors import UniqueViolation
from pydantic_core import to_jsonable_python
from sqlalchemy import (
    ColumnElement,
    FromClause,
    Select,
    String,
    Table,
    cast,
    delete,
    exists,
    false,
    insert,
    select,
    true,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import models, registry
from druks.accounts.context import current_account_id
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api.dependencies import SessionDep
from druks.apps import App
from druks.chat.bots.dependencies import get_bot_user
from druks.chat.dependencies import current_conversation
from druks.chat.models import Conversation
from druks.durable.constants import TASK_QUEUE
from druks.durable.engine import enqueue_in_transaction
from druks.durable.schemas import WorkflowStart
from druks.exceptions import DruksError
from druks.files import File
from druks.files.models import FileRecord
from druks.services.constants import NO_SIGN_IN_CLIENT
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.github import Github
from druks.services.github.exceptions import RepositoryNotFoundError
from druks.signals import following_event
from druks.workflows import Workflow

from . import account_calls, constants, python_types, schemas, spec, steps
from .contracts import StoredFile
from .datastructures import BodyEntry
from .exceptions import StartRefusedError


def require_guest_access(
    record: spec.Record | None,
) -> abc.Callable[..., abc.Awaitable[str | None]]:
    """An operator needs no guest. Each other account needs a conversation and a
    record that guests can use."""

    async def get_guest(
        session: SessionDep, conversation: Conversation | None = Depends(current_conversation)
    ) -> str | None:
        account = await Account.get_current(session)
        if account and account.kind != AccountKind.OPERATOR:
            # A number's admin can also see conversations of the number's account.
            if conversation and conversation.account_id != account.id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
            user = await get_bot_user(conversation)
            if not record or not record.guest_field:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "Guests cannot use this action. Ask a team member for help.",
                )
            return user.phone or user.id

    return get_guest


def is_visible_to_guest(
    record: spec.Record, table: FromClause, guest: str | None
) -> ColumnElement[bool]:
    """The row rule for generated actions. Operators and workflow steps have no guest."""
    if not guest:
        return true()
    if field := record.guest_field:
        return table.c[field.name] == guest
    return false()


def list_record_actions(
    record: spec.Record, records: dict[str, spec.Record], subjects: set[str]
) -> list[str]:
    actions = []
    if record.name in subjects and not record.saves:
        actions.append("add")
    if list_edit_entries(record, records):
        actions.append("edit")
    if record.name in subjects:
        actions.append("remove")
    return [*actions, "list"]


def list_guest_operations(manifest: spec.App) -> list[str]:
    """The ids of the operations of ``manifest`` that a guest can use: the actions of
    each record with a guest field, and the start of each workflow on such a record."""
    records = {record.name: record for record in manifest.records}
    guest_records = [record for record in manifest.records if record.guest_field]
    operations = [
        get_record_operation(action, record)
        for record in guest_records
        for action in list_record_actions(record, records, manifest.subjects)
    ]
    for workflow in manifest.workflows:
        if workflow.runs.on_demand and records.get(workflow.record) in guest_records:
            operations.append(get_start_operation(workflow))
    return operations


def get_routes(app: type[App], manifest: spec.App) -> APIRouter:
    """The actions of the App file of ``app``. A record that a workflow of the file works
    on has an add and a remove. A record with ``saves`` has no add, because only its
    events add rows. A record with an ``editable`` field has an edit. A workflow that
    runs ``onDemand`` has a start. Each record has a list. The actions on a row whose key
    is a sign-in are only for the person who signed in, as ``get_row`` says.

    With ``saves.in``, an event or a step can add a row to the list of an owner row."""
    router = APIRouter(prefix="/actions")
    records = {record.name: record for record in manifest.records}
    subjects = manifest.subjects
    for record in manifest.records:
        actions = list_record_actions(record, records, subjects)
        if "add" in actions:
            declare_add(router, app, record, manifest, records)
        if "edit" in actions:
            declare_edit(router, app, record, manifest, records)
        declare_previews(router, app, record, manifest, records)
        if "remove" in actions:
            declare_remove(router, app, record, manifest, records)
        declare_list(router, app, record, records)
    for workflow in manifest.workflows:
        if workflow.runs.on_demand:
            started = app.workflows.get(f"{app.name}.{workflow.name}")
            declare_start(router, started, workflow, records)
    return router


def get_workflow_routes() -> APIRouter:
    """The start of each Workflow file that runs ``onDemand``. A Workflow file has
    no record, so only an operator can start it here."""
    router = APIRouter(prefix="/api")
    for started, manifest in list_workflow_files():
        declare_start(router, started, manifest, {})
    return router


def list_workflow_files() -> list[tuple[type[Workflow], spec.Workflow]]:
    """Each Workflow file that runs ``onDemand``, with its class, by name. Its start and
    the Workflows page list the same files."""
    files = []
    for started in registry.workflow_registry.all():
        # A class of Python that names no app is in the registry too, and it has no file.
        if started.manifest and started.manifest.runs.on_demand:
            files.append((started, started.manifest))
    return sorted(files, key=lambda file: file[1].name)


def list_add_entries(
    record: spec.Record, manifest: spec.App, records: dict[str, spec.Record]
) -> list[BodyEntry]:
    """The values of the body of the add of ``record``, in the order of the body: its
    title or key, then the inputs of each workflow that runs ``onRecordAdd`` on it, each name
    once. An input named like a field takes the type of the field. An input is required
    when one of these workflows requires it, and its default is the first that the file
    gives. An add makes one row, so it takes no rows of a record."""
    key = record.key_field
    inputs = [
        entry
        for workflow in manifest.workflows
        if workflow.record == record.name and workflow.runs.on_record_add
        for entry in workflow.inputs
    ]
    fields = record.fields_by_name
    entries = []
    if field := record.naming_field:
        entries.append(BodyEntry(field.name, field, field.get_label(), field.help, True, None))
    for entry in inputs:
        declaration = fields.get(entry.name, entry)
        is_listed = any(each.name == entry.name for each in entries)
        if is_listed or declaration is key or (declaration.many and declaration.type in records):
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


def list_edit_entries(record: spec.Record, records: dict[str, spec.Record]) -> list[BodyEntry]:
    """The values of the body of the edit of ``record``: its ``editable`` fields, in the
    order of the file. Only a key is required. The rows that a ``many`` field lists are
    rows of their own, so the edit of the row that lists them does not write them."""
    return [
        BodyEntry(field.name, field, field.get_label(), field.help, field.key, None)
        for field in record.fields
        if field.editable and not (field.many and field.type in records)
    ]


def list_start_entries(
    workflow: spec.AppWorkflow | spec.Workflow, records: dict[str, spec.Record]
) -> list[BodyEntry]:
    """The values of the body of the start of ``workflow``: its inputs, in the order of
    the file. An input that the call leaves out takes its ``default``. An input named
    like a field of the record is never required and takes no default, because the row
    has that field."""
    fields = records[workflow.record].fields if workflow.record else []
    field_names = {field.name for field in fields}
    entries = []
    for entry in workflow.inputs:
        declaration = spec.find_declaration(entry, fields)
        is_optional = entry.optional or entry.name in field_names
        default = entry.default
        if entry.name in field_names:
            default = None
        entries.append(
            BodyEntry(
                name=entry.name,
                declaration=declaration,
                label=entry.label or declaration.get_label(),
                help=entry.help or declaration.help,
                is_required=not is_optional,
                default=default,
            )
        )
    return entries


def get_body_field(entry: BodyEntry, records: dict[str, spec.Record]) -> tuple:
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

    def read_empty_text_as_none(value):
        if value == "":
            return None
        return value

    return Annotated[python_type | None, pydantic.BeforeValidator(read_empty_text_as_none)]


def get_record_operation(action: str, record: spec.Record) -> str:
    """The id of the operation ``action`` (add, edit, remove, list, preview or
    preview_add) of ``record``."""
    return f"{action}_{models.snake_name(record.name)}"


def get_start_operation(workflow: spec.AppWorkflow | spec.Workflow) -> str:
    """The id of the operation that starts ``workflow``."""
    # A Workflow file has hyphens in its name, and the name of a tool has none.
    return f"start_{workflow.name.replace('-', '_')}"


def make_key(title: str, key_field: spec.Field, title_name: str) -> str:
    """Make a key from the letters and digits of the title. Refuse a title with no
    letter or digit and a key longer than the key field permits. Mark the title input."""
    characters = []
    for character in title.lower():
        if character.isalpha() or character.isdigit():
            characters.append(character)
        else:
            characters.append(" ")
    key = "-".join("".join(characters).split())
    if not key:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            [{"loc": ["body", title_name], "msg": "Give a name with a letter or a digit."}],
        )
    limit = key_field.max_length or constants.MAX_LENGTHS.get(key_field.type)
    if limit and len(key) > limit:
        message = f"The key can have at most {limit} characters. Give a shorter name."
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            [{"loc": ["body", title_name], "msg": message}],
        )
    return key


def declare_add(
    router: APIRouter,
    app: type[App],
    record: spec.Record,
    manifest: spec.App,
    records: dict[str, spec.Record],
) -> None:
    """Declare on ``router`` the route that adds a row of ``record``. Its body holds
    the title or key and the inputs of each workflow that runs ``onRecordAdd``.
    An input is required when one of these workflows requires it.

    The add starts one run of each of these workflows on the new row, in the order of
    the file, with the inputs that the workflow declares. A new row that joins the list
    of a row changes that row, and the add then starts the workflows that the change
    starts, as ``list_listeners`` says, but none on the new row. A workflow with an
    empty ``needs`` gets no run, and the add does not fail. The answer names each run
    that started, and each workflow that did not start with its row and its empty
    needs. The row and the runs are one transaction."""
    module = sys.modules[f"{app.package}.manifest"]
    table = getattr(module, record.name).__table__
    key = record.key_field
    listeners = [
        workflow
        for workflow in manifest.workflows
        if workflow.record == record.name and workflow.runs.on_record_add
    ]
    fields = record.fields_by_name
    entries = list_add_entries(record, manifest, records)
    calls = account_calls.list_account_calls(record, manifest.workflows, records)
    declarations = {entry.name: entry.declaration for entry in entries}
    body = {entry.name: get_body_field(entry, records) for entry in entries}
    body_model = python_types.create_model(
        f"add_{models.snake_name(record.name)}", body, schemas.ManifestInput
    )
    links = [
        field
        for field in record.fields
        if field.type in records and not field.many and field.name in body
    ]

    async def add(
        values: body_model,
        session: SessionDep,
        guest: str | None = Depends(require_guest_access(record)),
    ) -> dict:
        checked = await check_repositories(values.model_dump(), declarations)
        given = await check_sign_ins(session, checked, declarations)
        given = await check_granted_accounts(declarations.values(), given)
        if title := record.title_field:
            given[key.name] = make_key(given[title.name], key, title.name)
        # An input that is no field goes to the runs and is not kept.
        row = {name: value for name, value in given.items() if name in fields}
        if guest:
            row[record.guest_field.name] = guest
        await check_agents(session, record, row)
        row |= await get_link_columns(session, module, table, links, records, row, guest=guest)
        row |= await get_user_columns(session, app, record, row)
        row |= await get_file_columns(session, app, record, row)
        await check_account_calls(calls, row)
        try:
            async with session.begin_nested():
                row_id = await session.scalar(insert(table).values(row).returning(table.c.id))
        except IntegrityError as error:
            # Only a row with the key of another row is for the person to correct.
            if error.orig.sqlstate != UniqueViolation.sqlstate:
                raise
            label = record.get_label().lower()
            if title:
                message = f"A {label} with this name exists. Give another name."
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    [{"loc": ["body", title.name], "msg": message}],
                ) from error
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                # A refusal names a sign-in as the person gave it, not by its id.
                f"A {label} with the key '{checked[key.name]}' exists. Give another key.",
            ) from error
        await set_timers(session, module, manifest.workflows, record, row_id=row_id, values=row)
        added = await session.get(getattr(module, record.name), row_id)
        started = []
        not_started = []
        for workflow in listeners:
            listener = app.workflows.get(f"{app.name}.{workflow.name}")
            try:
                # A workflow reads only its own inputs in the body.
                inputs = await check_start(session, listener, given, added, guest=guest)
            except StartRefusedError as error:
                if not error.needs:
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)
                    ) from error
                not_started.append({"workflow": workflow.name, "row": row_id, "needs": error.needs})
                continue
            with following_event():
                run_id = await listener.start(inputs, subject=added)
            started.append({"workflow": workflow.name, "run": run_id})
        starts, change_not_started = await list_listeners(
            session,
            module,
            manifest.workflows,
            records,
            get_owner_changes(record, records, added),
            guest=guest,
            new_row=(record.name, row_id),
        )
        started += await start_listeners(session, app, starts)
        not_started += change_not_started
        return {
            "id": added.id,
            "key": given[key.name] if title else added.key,
            "message": f"**{added.key}** added.",
            "started": started,
            "not_started": not_started,
        }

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
    record: spec.Record,
    manifest: spec.App,
    records: dict[str, spec.Record],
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
    calls = account_calls.list_account_calls(record, manifest.workflows, records)
    # Only a new account or a new file gets the check of the client. A person can thus
    # correct the text of a row that already holds a file that the client refuses.
    sent = [field.name for call in calls for field in call["accounts"]]
    sent += [
        name
        for call in calls
        for names in call["fields"].values()
        for name in names
        if record.fields_by_name[name].type == "file"
    ]
    sent_names = {f"{record.name}.{name}" for name in sent}
    # A workflow makes the rows of a list again after the edit, from the accounts that the
    # row holds. A list whose rows alone hold the accounts stays as it is.
    remade = {call["list"] for call in calls} - {
        call["list"] for call in calls if not call["accounts"]
    }
    body = {}
    for entry in entries:
        python_type = python_types.value_type(entry.declaration, records)
        if not entry.is_required:
            python_type = take_empty_as_none(python_type)
        body[entry.name] = (python_type, None)
    body_model = python_types.create_model(
        f"edit_{models.snake_name(record.name)}", body, schemas.Edit
    )
    declarations = {entry.name: entry.declaration for entry in entries}

    async def edit(
        row_id: int,
        values: body_model,
        session: SessionDep,
        guest: str | None = Depends(require_guest_access(record)),
    ) -> dict:
        existing = await get_row(session, model, record, row_id, guest)
        checked = await check_repositories(values.model_dump(exclude_unset=True), declarations)
        given = await check_sign_ins(session, checked, declarations)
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
                    guest=guest,
                )
                if sent_names & changed.get((record.name, row_id), set()):
                    row = await steps.read_record(session, module, record, records, row_id)
                    await check_account_calls(
                        calls, {name: value for name, value in row.items() if name not in remade}
                    )
        except IntegrityError as error:
            # Only a row with the key of another row is for the person to correct.
            if error.orig.sqlstate != UniqueViolation.sqlstate:
                raise
            label = record.get_label().lower()
            key = record.key_field.name
            if key in given:
                conflict = f"A {label} with the key '{checked[key]}' exists. Give another key."
            elif record.title_field:
                # The form shows the title and never the key that Druks made from it.
                conflict = (
                    f"The list that the edit moves the {label} to has a {label} with this "
                    "name. Link another row."
                )
            else:
                # The key of a listed record is unique only among the rows of one owner
                # row, so a move to the list of another row can find the key there.
                conflict = (
                    f"The list that the edit moves the {label} to has a {label} with the "
                    f"key '{existing.read_value(key)}'. Link another row, or give another key."
                )
            raise HTTPException(status.HTTP_409_CONFLICT, conflict) from error
        # update_row uses an UPDATE statement, so the loaded row can still have the old key.
        await session.refresh(existing)
        starts, not_started = await list_listeners(
            session, module, manifest.workflows, records, changed, guest=guest
        )
        started = await start_listeners(session, app, starts)
        return {
            "id": row_id,
            "message": f"**{existing.key}** saved.",
            "started": started,
            "not_started": not_started,
        }

    edit.__doc__ = " ".join(filter(None, [f"Edit a {record.name}.", record.description]))
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/{{row_id}}/edit",
        edit,
        methods=["PATCH"],
        operation_id=get_record_operation("edit", record),
        tags=["agent"],
    )


def declare_previews(
    router: APIRouter,
    app: type[App],
    record: spec.Record,
    manifest: spec.App,
    records: dict[str, spec.Record],
) -> None:
    """Declare on ``router`` the two routes that give what each call for an account sends
    for a row of ``record``, as ``account_calls.fill_account_calls`` says. A record with
    no such call has neither. The shell draws the answer, such as the post on each account.

    One route takes the values of the add form, before the row exists. It takes no file,
    because the form stores a file only when the person sends it. A link of the form holds
    the fields of its row, as a step reads it. The other route takes the id of a row, and
    each text that a person changed in a question about the row, by the name of its field.
    It refuses each other field. Neither route writes.

    Each call of the answer gives ``call``, ``account``, the name of its account,
    ``values``, what fills each other argument, with a file as a ``ui.FileSummary``, and
    ``fields``, the fields of the record that each argument reads."""
    calls = account_calls.list_account_calls(record, manifest.workflows, records)
    if not calls:
        return
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    name = models.snake_name(record.name)
    body = {
        entry.name: (take_empty_as_none(python_types.value_type(entry.declaration, records)), None)
        for entry in list_add_entries(record, manifest, records)
        if entry.declaration.type != "file"
    }
    body_model = python_types.create_model(f"preview_add_{name}", body, schemas.ManifestInput)
    links = [
        field
        for field in record.fields
        if field.type in records and not field.many and field.name in body
    ]
    texts = {
        text: (str, None)
        for field in record.fields
        if field.type == "approval"
        for text in record.get_editable_fields(field)
    }
    edits_model = python_types.create_model(f"preview_{name}", texts, schemas.Edit)

    async def get_previews(values: dict) -> list[dict]:
        services = registry.service_registry.list_granted_account_services()
        names = {}
        previews = []
        for sent in await account_calls.fill_account_calls(calls, values):
            slug = sent["call"].partition(".")[0]
            if slug not in names:
                names[slug] = await services[slug].list_granted_accounts()
            previews.append(
                {
                    "call": sent["call"],
                    # An account that the install no longer has shows its ID.
                    "account": names[slug].get(sent["account"]) or sent["account"],
                    "values": sent["arguments"],
                    "fields": sent["fields"],
                }
            )
        return to_jsonable_python(previews, by_alias=True)

    async def preview_add(
        values: body_model,
        session: SessionDep,
        guest: str | None = Depends(require_guest_access(record)),
    ) -> list[dict]:
        given = values.model_dump()
        for link in links:
            linked = records[link.type]
            if given[link.name]:
                linked_id = await get_linked_row_id(
                    session, module, linked, link.name, given[link.name], guest=guest
                )
                given[link.name] = await steps.read_record(
                    session, module, linked, records, linked_id
                )
        return await get_previews(given)

    async def preview(
        row_id: int,
        edits: edits_model,
        session: SessionDep,
        guest: str | None = Depends(require_guest_access(record)),
    ) -> list[dict]:
        await get_row(session, model, record, row_id, guest)
        row = await steps.read_record(session, module, record, records, row_id)
        return await get_previews(row | edits.model_dump(exclude_unset=True))

    router.add_api_route(
        f"/records/{name}/preview",
        preview_add,
        methods=["POST"],
        operation_id=get_record_operation("preview_add", record),
    )
    router.add_api_route(
        f"/records/{name}/{{row_id}}/preview",
        preview,
        methods=["POST"],
        operation_id=get_record_operation("preview", record),
    )


def declare_remove(
    router: APIRouter,
    app: type[App],
    record: spec.Record,
    manifest: spec.App,
    records: dict[str, spec.Record],
) -> None:
    """Declare on ``router`` the route that removes a row of ``record``. Postgres also
    deletes the rows that the row lists, and empties each link to the row. The remove
    first cancels the live runs of the row and of each row that Postgres deletes with
    it. DBOS cancels a run at once, outside the transaction of the delete, so a run
    stays cancelled when the delete fails.

    A removed row that a row lists changes that row, and the remove then starts the
    workflows that the change starts, as ``list_listeners`` says. A row that Postgres
    deletes or empties changes nothing. The answer names each run that started, and each
    workflow that did not start with its row and its empty needs."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)

    async def remove(
        row_id: int, session: SessionDep, guest: str | None = Depends(require_guest_access(record))
    ) -> dict:
        row = await get_row(session, model, record, row_id, guest)
        changed = get_owner_changes(record, records, row)
        await remove_rows(session, module, record, records, [row])
        starts, not_started = await list_listeners(
            session, module, manifest.workflows, records, changed, guest=guest
        )
        started = await start_listeners(session, app, starts)
        return {
            "message": f"**{row.key}** removed.",
            "started": started,
            "not_started": not_started,
        }

    remove.__doc__ = " ".join(filter(None, [f"Remove a {record.name}.", record.description]))
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/{{row_id}}",
        remove,
        methods=["DELETE"],
        operation_id=get_record_operation("remove", record),
        tags=["agent"],
    )


async def remove_rows(
    session: AsyncSession,
    module: ModuleType,
    record: spec.Record,
    records: dict[str, spec.Record],
    rows: abc.Sequence[models.Model],
) -> int:
    """Remove ``rows`` of ``record``, and give how many rows of ``record`` went. Postgres
    deletes with them each row that they list, so the live runs of all those rows stop
    first."""
    app = registry.get_app_by_module(module.__name__)
    table = getattr(module, record.name).__table__
    removed = [(record, rows)]

    # Each row that Postgres deletes can list rows of its own.
    for owner, owner_rows in removed:
        for field in owner.fields:
            if field.many and field.type in records:
                listed = getattr(module, field.type)
                owner_link = listed.__table__.c[owner.link_column]
                query = select(listed).where(owner_link.in_([row.id for row in owner_rows]))

                if listed_rows := (await session.scalars(query)).all():
                    removed.append((records[field.type], listed_rows))
    for removed_record, removed_rows in removed:
        for workflow in app.workflows.all():
            if workflow.subject is getattr(module, removed_record.name):
                for row in removed_rows:
                    failure = f"The {record.get_label().lower()} was removed."
                    await workflow.cancel(row, failure=failure)
    result = await session.execute(delete(table).where(table.c.id.in_([row.id for row in rows])))
    return result.rowcount


def declare_list(
    router: APIRouter, app: type[App], record: spec.Record, records: dict[str, spec.Record]
) -> None:
    """Declare on ``router`` the route that lists the rows of ``record``, newest first by
    id, and at most ``limit`` of them. ``before`` gives the rows older than a row, and
    the answer gives ``next_cursor`` while older rows are left, so a caller reads a big
    table part by part. A record with a key field takes ``key``, for the rows with that
    key, and ``search``, for the rows whose key holds a text. The key of a listed record
    is unique only among the rows of one owner row, so a key can give more than one row.

    A row holds its ``id``, its ``key``, the ``owner`` row that lists it, and its
    ``fields`` by name. A link holds the id and the key of the linked row, a ``user``
    field holds the username, and a ``file`` field holds the id, the name, the size and
    the content type of the file. An approval gives the username and the time only while
    the approved values match the row. The rows that
    a ``many`` field lists are rows of their own, so the list of their record gives
    them. A markdown field is in a row only for a call with ``key``, because a page of
    long texts would be too long an answer.

    A row whose key is a sign-in is only for the person who signed in, as ``get_row``
    says, so the list gives only the rows of the caller, and nothing tells that another
    row exists. It shows the login of the sign-in, never its id, and takes no ``key`` and
    no ``search``: a person has one row for each sign-in."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    key = record.key_field
    holds_a_sign_in = spec.holds_a_sign_in(record, records)
    query_model = schemas.ListQuery
    if key and not holds_a_sign_in:
        query_model = pydantic.create_model(
            f"list_{models.snake_name(record.name)}",
            __base__=schemas.ListQuery,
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
    owners = [owner.name for owner in records.values() if owner.find_list_of(record)]

    async def list_rows(
        query: Annotated[query_model, Query()],
        session: SessionDep,
        guest: str | None = Depends(require_guest_access(record)),
    ) -> dict:
        given = query.model_fields_set
        visible = model.get_visible_rows(await Account.get_current(session))
        newest = (
            select_rows(record, visible)
            .where(is_visible_to_guest(record, visible, guest))
            .order_by(visible.c.id.desc())
        )
        statement = newest.limit(query.limit + 1)
        if query.before:
            statement = statement.where(visible.c.id < query.before)
        if "key" in given:
            statement = statement.where(visible.c[key.name] == query.key)
        if "search" in given:
            # No B-tree index finds a text inside a key, so a search reads the whole table,
            # about 100 ms on 100,000 rows. A trigram index would need the pg_trgm extension.
            statement = statement.where(
                cast(visible.c[key.name], String).icontains(query.search, autoescape=True)
            )
        rows = (await session.execute(statement)).mappings().all()
        next_cursor = rows[query.limit - 1]["id"] if len(rows) > query.limit else None
        rows = rows[: query.limit]
        owner_links = {name: records[name].link_column for name in owners}
        # Two links can name one record, so the ids of each record are read together.
        row_ids = {name: [row[column] for row in rows] for name, column in owner_links.items()}
        for link in links:
            row_ids[link.type] = row_ids.get(link.type, []) + [row[link.name] for row in rows]
        keys = {
            name: await read_keys(session, module, records[name], ids, guest)
            for name, ids in row_ids.items()
        }
        own_keys = {row["id"]: key and str(row[key.name]) for row in rows}
        if holds_a_sign_in:
            # The key column holds the id of the sign-in, and the row shows its login.
            signed_in = select(model).where(model.id.in_(own_keys))
            own_keys = {row.id: str(row) for row in await session.scalars(signed_in)}
        answered = []
        for row in rows:
            fields = {}
            for field in record.stored_fields:
                if (field.many and field.type in records) or (
                    field.type == "markdown" and "key" not in given
                ):
                    continue
                value = row[field.name]
                if field.key:
                    value = own_keys[row["id"]]
                elif field.type in records:
                    if value in keys[field.type]:
                        value = {"id": value, "key": keys[field.type][value]}
                    else:
                        value = None
                elif field.type == "file":
                    value = value and StoredFile.model_validate(value).model_dump()
                elif field.type == "approval":
                    value = record.get_approval(field, row)
                fields[field.name] = value
            # A listed row belongs to one row of one owner, as loader.declare_records says.
            owner = next(
                (
                    {"record": name, "id": row[column], "key": keys[name][row[column]]}
                    for name, column in owner_links.items()
                    if row[column] in keys[name]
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
    record: spec.Record,
    row_ids: list[int | None],
    guest: str | None,
) -> dict[int, str | None]:
    """The key of each visible row of ``record`` whose id is in ``row_ids``, by its id,
    as a link input needs it. A row of a record with no key field shows itself by its
    title or by its record and its id, so its key is None."""
    table = getattr(module, record.name).__table__
    row_ids = [row_id for row_id in row_ids if row_id]
    key = record.key_field
    visible = is_visible_to_guest(record, table, guest)
    if not key:
        if guest:
            query = select(table.c.id).where(table.c.id.in_(row_ids), visible)
            return dict.fromkeys(await session.scalars(query))
        return dict.fromkeys(row_ids)
    found = await session.execute(
        select(table.c.id, table.c[key.name]).where(table.c.id.in_(row_ids), visible)
    )
    return {row_id: str(value) for row_id, value in found.all()}


def declare_start(
    router: APIRouter,
    started: type[Workflow],
    workflow: spec.AppWorkflow | spec.Workflow,
    records: dict[str, spec.Record],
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
    read them. On a row with a going run of the workflow, the start answers a run that
    waits behind it: the run that waits already when the start gives no input, else a
    new run."""
    record = records[workflow.record] if workflow.record else None
    entries = list_start_entries(workflow, records)
    declarations = {entry.name: entry.declaration for entry in entries}
    body = {entry.name: get_body_field(entry, records) for entry in entries}
    body_model = python_types.create_model(f"start_{workflow.name}", body, schemas.ManifestInput)
    # A tool call with no arguments sends no body, so a start that requires no input
    # takes none.
    if any(default is ... for _, default in body.values()):
        body_parameter = Body()
    else:
        body_parameter = Body(default_factory=body_model)
    label = started.get_label()

    async def start_run(
        session: AsyncSession,
        values: pydantic.BaseModel,
        row: models.StoredSubject | None,
        guest: str | None,
    ) -> WorkflowStart:
        try:
            inputs = await check_start(session, started, values.model_dump(), row, guest=guest)
        except StartRefusedError as error:
            reason = str(error)
            if error.needs:
                names = ", ".join(f"'{need}'" for need in error.needs)
                source = "the call or in the row" if record else "the call"
                reason = (
                    f"The workflow '{workflow.name}' cannot start, because these needs are "
                    f"empty: {names}. Give each a value in {source}, then start the workflow again."
                )
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, reason) from error
        # A start whose inputs are all empty gives no input, so it joins the run that waits.
        # A value of 0 or false is an input.
        # ast-grep-ignore: rule-2
        filled = {name: value for name, value in inputs.items() if value is not None}
        checked = await check_repositories(filled, declarations)
        given = await check_sign_ins(session, checked, declarations)
        run_id = await started.start(given, subject=row)

        if row:
            message = f"**{label}** started for {row.key}."
        else:
            message = f"**{label}** started."
        return WorkflowStart(id=run_id, message=message)

    if record:

        async def start(
            row_id: int,
            values: Annotated[body_model, body_parameter],
            session: SessionDep,
            guest: str | None = Depends(require_guest_access(record)),
        ) -> WorkflowStart:
            row = await get_row(session, started.subject, record, row_id, guest)
            return await start_run(session, values, row, guest)

        path = (
            f"/records/{models.snake_name(record.name)}/{{row_id}}/workflows/{workflow.name}/start"
        )
        description = f"Start {workflow.name} on a {record.name}."
    else:

        async def start(
            values: Annotated[body_model, body_parameter],
            session: SessionDep,
            guest: str | None = Depends(require_guest_access(record)),
        ) -> WorkflowStart:
            return await start_run(session, values, None, guest)

        path = f"/workflows/{workflow.name}/start"
        description = f"Start {workflow.name}."

    start.__doc__ = workflow.description or description
    if workflow.inputs:
        start.__doc__ += f" Inputs: {', '.join(entry.name for entry in workflow.inputs)}."
    router.add_api_route(
        path,
        start,
        methods=["POST"],
        status_code=status.HTTP_202_ACCEPTED,
        operation_id=get_start_operation(workflow),
        tags=["agent"],
    )


async def check_start(
    session: AsyncSession,
    listener: type[Workflow],
    given: dict,
    row: models.StoredSubject | None,
    *,
    guest: str | None,
) -> dict:
    """Raise ``StartRefusedError`` when no run of ``listener``, the workflow of a file, can start
    on ``row`` with the inputs ``given``: a value does not fit its input, a link names no
    row, a ``user`` input names nobody who can use the app, a ``file`` input names no file
    of the app, an input typed with a service names no account of its install, or a need
    is empty. Each start of a workflow of a file goes through this
    check. Give the inputs of the start: ``given`` with the ID of each account, as
    ``check_granted_accounts`` gives it."""
    manifest = listener.manifest
    fields = listener.records[manifest.record].fields if manifest.record else []
    # A Workflow file has no app.
    app = registry.get_app(listener.app) if listener.app else None
    try:
        values = listener._run_input_model.model_validate(given)
        for entry in manifest.inputs:
            value = given.get(entry.name)
            if value:
                kind = spec.find_declaration(entry, fields).type
                if kind == "user":
                    await get_user(session, app, entry.name, value)
                elif kind == "file":
                    await get_file(session, app, entry.name, value)
        declarations = [spec.find_declaration(entry, fields) for entry in manifest.inputs]
        inputs = await check_granted_accounts(declarations, given)
        needs = await list_empty_needs(
            session,
            # The class of a workflow of an App file is in the module of the tables of
            # its app. A Workflow file has no table, so the check reads nothing there.
            sys.modules[listener.__module__],
            manifest,
            listener.records,
            values,
            row,
            guest=guest,
        )
    except pydantic.ValidationError as error:
        raise StartRefusedError(steps.get_reasons(error), []) from error
    except HTTPException as error:
        raise StartRefusedError(error.detail, []) from error
    if needs:
        raise StartRefusedError(f"empty needs {', '.join(needs)}", needs)
    return inputs


def is_empty_need(value) -> bool:
    """Whether a ``needs`` reads ``value`` as empty: no value, an empty text, an empty
    list or false. The number 0 is a value."""
    return not value and type(value) not in (int, float)


async def list_empty_needs(
    session: AsyncSession,
    module: ModuleType,
    workflow: spec.AppWorkflow | spec.Workflow,
    records: dict[str, spec.Record],
    values: pydantic.BaseModel,
    row: models.StoredSubject | None,
    *,
    guest: str | None,
) -> list[str]:
    """The ``needs`` of ``workflow`` that are empty for a start on ``row`` with the body
    ``values``, as ``is_empty_need`` says. Druks reads each need in the row that a link of
    the body names, or else in the body, or else in ``row``. A link of the body whose key
    names no row is a 422. ``module`` holds the tables of the records."""
    given = values.model_dump(exclude_none=True)
    record = records[workflow.record] if workflow.record else None
    fields = record.fields if record else []
    declarations = {entry.name: spec.find_declaration(entry, fields) for entry in workflow.inputs}

    async def get_input_links(entries: abc.Iterable[spec.Entry], inputs: dict) -> dict[str, int]:
        linked = {}
        for entry in entries:
            if entry.name in inputs:
                value = inputs[entry.name]
                if entry.type in records and not entry.many:
                    linked[entry.name] = await get_linked_row_id(
                        session, module, records[entry.type], entry.name, value, guest=guest
                    )
                elif guest and (entry.fields or entry.type in records):
                    children = entry.fields or records[entry.type].stored_fields
                    for item in value if entry.many else [value]:
                        await get_input_links(children, item)
        return linked

    async def read_field(owner: spec.Record, row_id: int, path: list[str]):
        # A link holds the id of a linked row, so the read goes on in that row. A listed
        # record is no column: its rows link back to the row that lists them.
        for name in path:
            field = next(field for field in owner.fields if field.name == name)
            if field.many and field.type in records:
                listed = getattr(module, field.type).__table__
                owner_link = listed.c[owner.link_column]
                return (
                    await session.scalars(select(listed.c.id).where(owner_link == row_id))
                ).all()
            table = getattr(module, owner.name).__table__
            if field.type == "approval":
                query = select_rows(owner, table).where(table.c.id == row_id)
                current = dict((await session.execute(query)).mappings().one())
                # The start writes its inputs to this row before the first step.
                if owner is record and row and row.id == row_id:
                    for covered in owner.fields:
                        if covered.name in field.covers and covered.name in given:
                            value = given[covered.name]
                            if covered.type == "file" and value:
                                value = File(id=value)
                            current[covered.name] = value
                return owner.get_approval(field, current)
            value = await session.scalar(select(table.c[name]).where(table.c.id == row_id))
            if field.type not in records or not value:
                return value
            owner, row_id = records[field.type], value
        return row_id

    linked = await get_input_links(declarations.values(), given)
    empty = []
    for need in workflow.needs:
        first, *rest = need.split(".")
        if first in constants.FACTS:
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
    workflows: list[spec.AppWorkflow],
    record: spec.Record,
    records: dict[str, spec.Record],
    *,
    row_id: int,
    values: dict,
    guest: str | None,
) -> dict[tuple[str, int], set[str]]:
    """Write ``values``, by the names of the fields of ``record``, to its row with the id
    ``row_id``. A link gives the key of a row, a ``user`` field gives a username, and a
    ``file`` field gives a file as ``get_file_columns`` takes it. Druks writes only the
    columns whose value differs, as ``is_changed`` says, and sets the timers of the
    columns that it writes, as ``set_timers`` says.
    Give the names that match in ``onRecordChange`` for each changed row. A move
    between lists also changes both owner rows."""
    table = getattr(module, record.name).__table__
    links = [field for field in record.fields if field.type in records and not field.many]
    await check_agents(session, record, values)
    values = await check_granted_accounts(record.fields, values)
    columns = values | await get_link_columns(
        session, module, table, links, records, values, guest=guest
    )
    app = registry.get_app_by_module(module.__name__)
    columns |= await get_user_columns(session, app, record, values)
    columns |= await get_file_columns(session, app, record, values)
    return await update_columns(
        session, module, workflows, record, records, row_id=row_id, columns=columns
    )


async def update_columns(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[spec.AppWorkflow],
    record: spec.Record,
    records: dict[str, spec.Record],
    *,
    row_id: int,
    columns: dict,
) -> dict[tuple[str, int], set[str]]:
    """Write the columns that differ and give the changes for ``onRecordChange``."""
    table = getattr(module, record.name).__table__
    stored = (await session.execute(select(table).where(table.c.id == row_id))).mappings().one()
    differing = {name: value for name, value in columns.items() if is_changed(value, stored[name])}
    changed = {}

    if differing:
        await session.execute(update(table).where(table.c.id == row_id).values(differing))
        await set_timers(session, module, workflows, record, row_id=row_id, values=differing)
        changed[record.name, row_id] = get_changed_names(record, differing, stored)
        for owner in records.values():
            field = owner.find_list_of(record)
            owner_link = owner.link_column

            if field and owner_link in differing:
                for owner_id in (stored[owner_link], differing[owner_link]):
                    if owner_id:
                        changed[owner.name, owner_id] = {owner.name, f"{owner.name}.{field.name}"}
    return changed


def get_changed_names(record: spec.Record, columns: dict, stored=None) -> set[str]:
    """The names that match in ``onRecordChange`` for the columns that Druks wrote.
    A null clears a field on an existing row. On a new row the field is already empty.
    An approval changes when the value that a reader sees changes."""
    names = {record.name}

    for field in record.fields:
        if field.type == "approval" and stored:
            if field.name not in columns and columns.keys().isdisjoint(field.covers):
                continue
            before = record.get_approval(field, stored)
            after = record.get_approval(field, {**stored, **columns})

            if before != after:
                names.add(f"{record.name}.{field.name}")
        elif field.name in columns and (stored or is_changed(columns[field.name], None)):
            names.add(f"{record.name}.{field.name}")
    return names


async def set_timers(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[spec.AppWorkflow],
    record: spec.Record,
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
                    "workflow_name": constants.TIMER_WORKFLOW,
                    "queue_name": TASK_QUEUE,
                    "workflow_id": (
                        f"{constants.TIMER_WORKFLOW}:{kind}:{row_id}:{instant.isoformat()}"
                    ),
                    "delay_seconds": (instant - now).total_seconds(),
                }
                await enqueue_in_transaction(
                    session, options, kind, row_id, instant.isoformat(), current_account_id.get()
                )


def get_owner_changes(
    record: spec.Record, records: dict[str, spec.Record], row: models.StoredSubject
) -> dict[tuple[str, int], set[str]]:
    """The changes to the rows that list ``row`` when it joins or leaves their lists."""
    changed = {}
    for owner in records.values():
        if field := owner.find_list_of(record):
            owner_id = getattr(row, owner.link_column)

            if owner_id:
                changed[owner.name, owner_id] = {owner.name, f"{owner.name}.{field.name}"}
    return changed


async def list_listeners(
    session: AsyncSession,
    module: ModuleType,
    workflows: list[spec.AppWorkflow],
    records: dict[str, spec.Record],
    changed: dict[tuple[str, int], set[str]],
    *,
    guest: str | None,
    new_row: tuple[str, int] | None = None,
) -> tuple[list[dict], list[dict]]:
    """The runs that a change of the rows ``changed`` starts. Each record name and row id
    give the names that match in ``onRecordChange``.

    A workflow can name the record R or a field of R that changed.
    A workflow on R starts on the changed row. A workflow on another
    record starts on each of its rows that link to the changed row: through a field
    typed with R, or through a ``many`` field that lists the changed row. A workflow
    starts at most once on a row, and no workflow starts on ``new_row``, the row of an
    add.

    Druks reads the ``needs`` of each start as the start action does, with no input.
    Give the starts, each the workflow and the id of its row, and the workflows that do
    not start, each with its row and its empty needs. A start on a row that ``guest``
    does not see is not visible, and a workflow that does not start on such a row is
    left out, so the answer to a guest names only the rows of the guest."""
    targets = {}
    for workflow in workflows:
        for (record_name, row_id), names in changed.items():
            if names.isdisjoint(workflow.runs.on_record_change):
                continue
            if workflow.record == record_name:
                targets[workflow.name, row_id] = workflow
                continue
            listening = getattr(module, workflow.record).__table__
            changed_table = getattr(module, record_name).__table__
            for field in records[workflow.record].fields:
                if field.type == record_name:
                    if field.many:
                        # A listed row names the row that lists it.
                        owner_link = records[workflow.record].link_column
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
    for (workflow_name, row_id), workflow in targets.items():
        if (workflow.record, row_id) == new_row:
            continue
        model = getattr(module, workflow.record)
        row = await session.get(model, row_id)
        is_visible = await session.scalar(
            select(
                exists().where(
                    model.id == row_id,
                    is_visible_to_guest(records[workflow.record], model.__table__, guest),
                )
            )
        )
        # The workflow starts for the row's own people, so no guest limits the read.
        empty = await list_empty_needs(
            session, module, workflow, records, schemas.ManifestInput(), row, guest=None
        )
        if not empty:
            starts.append({"workflow": workflow_name, "row": row_id, "is_visible": is_visible})
        elif is_visible:
            not_started.append({"workflow": workflow_name, "row": row_id, "needs": empty})
    return starts, not_started


async def start_listeners(session: AsyncSession, app: type[App], starts: list[dict]) -> list[dict]:
    """Start a run of each of ``starts``, from ``list_listeners``, with no input, as the
    caller. Give each workflow of a visible start with the id of its run."""
    started = []
    with following_event():
        for entry in starts:
            listener = app.workflows.get(f"{app.name}.{entry['workflow']}")
            row = await session.get(listener.subject, entry["row"])
            run_id = await listener.start(subject=row)
            if entry["is_visible"]:
                started.append({"workflow": entry["workflow"], "run": run_id})
    return started


async def check_repositories(values: dict, declarations: dict[str, spec.Entry]) -> dict:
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


async def check_sign_ins(
    session: AsyncSession, values: dict, declarations: dict[str, spec.Entry]
) -> dict:
    """``values`` with the id of a sign-in in place of each value typed with a service.
    ``declarations`` gives the part that types each name. A person gives the login of one
    of their own sign-ins, so nobody names the sign-in of another person.
    A value that names none is a 422 that lists the sign-ins of the caller."""
    services = registry.service_registry.list_sign_in_services()
    checked = dict(values)
    for name, declaration in declarations.items():
        service = services.get(declaration.type)
        # The edit leaves out the fields that it does not change.
        if not (service and values.get(name)):
            continue
        if not await service.has_sign_in(session):
            raise ServiceNotConnectedError(
                service.slug, NO_SIGN_IN_CLIENT.format(title=service.title)
            )
        account = await Account.get_current(session)
        connections = await service.list_for_account(account)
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
    model: type[models.StoredSubject],
    record: spec.Record,
    row_id: int,
    guest: str | None,
):
    """The row of ``model`` with the id ``row_id``. An id that names no row is a 404. A
    row that the caller does not see is a 404 too, so the answer does not tell that
    the row exists."""
    account = await Account.get_current(session)
    row = await session.scalar(
        select(model).where(
            model.id == row_id,
            model.is_visible_to(account),
            is_visible_to_guest(record, model.__table__, guest),
        )
    )
    if not row:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Druks has no {record.get_label().lower()} with the id {row_id}. "
            "Give the id of a row.",
        )
    return row


def get_granted_account_id(accounts: dict[str, str], *, name: str | None) -> str | None:
    """The ID of the account of ``accounts`` that ``name`` gives: an ID stays, and a name
    that one account has, with no case, gives the ID of that account. Each other value
    stays as it is, and ``check_granted_accounts`` refuses it."""
    # A ``forEach`` step gives null for a call that left the output out.
    if not name or name in accounts:
        return name
    named_ids = [
        account_id
        for account_id, account_name in accounts.items()
        if account_name.casefold() == name.casefold()
    ]
    return named_ids[0] if len(named_ids) == 1 else name


async def check_granted_accounts(declarations: abc.Iterable[spec.Entry], values: dict) -> dict:
    """``values`` with the ID of an account in place of each value typed with a service
    whose install grants Druks accounts at the provider. A value gives an account by its
    ID, or by its name with no case. A value that gives no account, and a name that two
    accounts have, is a 422 that lists the accounts. ``declarations`` gives the part that
    types each name: the fields of a record for a save, the inputs of a workflow for a
    start."""
    services = registry.service_registry.list_granted_account_services()
    checked = dict(values)
    for declaration in declarations:
        service = services.get(declaration.type)
        given = values.get(declaration.name)
        # Null empties the field, and an empty text gives no account.
        # ast-grep-ignore: rule-2
        if service and given is not None:
            accounts = await service.list_granted_accounts()
            account_ids = [
                get_granted_account_id(accounts, name=name)
                for name in (given if declaration.many else [given])
            ]
            refused = [
                account_id
                for account_id in account_ids
                # ast-grep-ignore: rule-2
                if account_id is not None and account_id not in accounts
            ]
            if refused:
                fix = f"Install {service.title} in Settings → Connections."
                if accounts:
                    offered = ", ".join(
                        f"{name} ({account_id})" for account_id, name in accounts.items()
                    )
                    fix = f"Give one of these accounts: {offered}."
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"'{declaration.name}' holds '{refused[0]}', which is not the ID or the "
                    f"name of one account of {service.title}. {fix}",
                )
            checked[declaration.name] = account_ids if declaration.many else account_ids[0]
    return checked


async def check_agents(session: AsyncSession, record: spec.Record, row: dict) -> None:
    """Refuse ``row``, the values that a save gives a row of ``record``, when a field of
    the type ``agent`` holds a slug that is not the slug of a public agent."""
    field_by_slug = {}
    for field in record.fields:
        # Null empties the field, and an empty text is the slug of no agent.
        # ast-grep-ignore: rule-2
        if field.type == "agent" and (value := row.get(field.name)) is not None:
            slugs = value if field.many else [value]
            # A ``forEach`` step gives null for a call that left the output out.
            # ast-grep-ignore: rule-2
            field_by_slug |= {slug: field.name for slug in slugs if slug is not None}
    if field_by_slug:
        public_slugs = {agent.slug for agent in await Agent.list_public(session)}
        for slug, name in field_by_slug.items():
            if slug not in public_slugs:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"'{name}' names '{slug}', which is not the slug of a public agent. "
                    "Choose a public agent.",
                )


async def get_link_columns(
    session: AsyncSession,
    module: ModuleType,
    table: Table,
    links: list[spec.Field],
    records: dict[str, spec.Record],
    row: dict,
    *,
    guest: str | None,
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
            row_id = await get_linked_row_id(
                session, module, records[link.type], link.name, row[link.name], guest=guest
            )
        columns[link.name] = row_id
        owner_link = records[link.type].link_column
        if owner_link in table.c:
            columns[owner_link] = row_id
    return columns


async def get_linked_row_id(
    session: AsyncSession,
    module: ModuleType,
    record: spec.Record,
    name: str,
    key: object,
    *,
    field: spec.Field | None = None,
    guest: str | None,
) -> int:
    """The id of the row of ``record`` whose ``field`` holds ``key``, the value that
    ``name`` gives. Without ``field``, the key of the record finds the row. A value
    that names no row or more than one row is a 422."""
    linked = getattr(module, record.name).__table__
    field = field or record.key_field
    kind = "key" if field.key else "value"
    # The key of a listed record is unique only among the rows of one owner row, and a
    # field that is no key is not unique, so a value can name more than one row.
    query = select(linked.c.id).where(
        linked.c[field.name] == key, is_visible_to_guest(record, linked, guest)
    )
    row_ids = (await session.scalars(query.limit(2))).all()
    if len(row_ids) != 1:
        found = "more than one row" if row_ids else "no row"
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"'{name}' gives the {kind} '{key}', and it names {found} of "
            f"'{record.get_label().lower()}'. Give the {kind} of one row.",
        )
    return row_ids[0]


async def list_users(session: AsyncSession, app: type[App] | None) -> list[Account]:
    """The users that a ``user`` value can name: each account that signs in and can use
    ``app``, by username. Each account that signs in can use a Workflow file, which has
    no app."""
    accounts = await Account.list_operators(session)
    users = [account for account in accounts if not app or await account.can_use_app(app)]
    return sorted(users, key=lambda account: account.username.casefold())


async def get_user(
    session: AsyncSession, app: type[App] | None, name: str, username: str
) -> Account:
    """The account of the user ``username``, which the ``user`` value ``name`` gives. A
    username of no account that signs in, and a user who cannot use ``app``, is a 422."""
    account = await Account.get_for_username(session, username)
    if not account or account.kind != AccountKind.OPERATOR:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"'{name}' gives the username '{username}', and no user of Druks has it. Give "
            "the username of a user who can use the app.",
        )
    if app and not await account.can_use_app(app):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"'{name}' gives the user '{account.username}', who cannot use the app "
            f"'{app.name}'. Ask an admin to add the account to a team that lists the app, "
            "or give another user.",
        )
    return account


async def check_account_calls(calls: list[dict], values: dict) -> None:
    """Refuse with a 422 what a call of ``calls`` cannot send for the row with ``values``,
    as ``account_calls.check_account_calls`` says."""
    try:
        await account_calls.check_account_calls(calls, values)
    except DruksError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error


async def get_file(session: AsyncSession, app: type[App], name: str, file_id: str) -> File:
    """The file ``file_id``, which the ``file`` value ``name`` gives. A file of another app
    and a file that someone deleted are a 422, so a value names only a file that a person
    of ``app`` can open."""
    stored = await session.get(FileRecord, file_id)
    if not stored or stored.deleted_at or stored.app != app.name:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"'{name}' gives the file '{file_id}', and the app '{app.name}' has no such file. "
            "Give a file that a person uploaded to the app, or that a step of the app saved.",
        )
    return File(id=stored.id, name=stored.name, size=stored.size, content_type=stored.content_type)


async def get_user_columns(
    session: AsyncSession, app: type[App], record: spec.Record, row: dict
) -> dict:
    """The columns that the ``user`` fields of ``row``, a row of ``record``, write. A
    value gives a username, and its column takes the id of the account, as ``get_user``
    finds it."""
    columns = {}
    for field in record.fields:
        if field.type == "user" and field.name in row:
            username = row[field.name]
            columns[field.name] = None
            if username:
                account = await get_user(session, app, field.name, username)
                columns[field.name] = account.id
    return columns


async def get_file_columns(
    session: AsyncSession, app: type[App], record: spec.Record, row: dict
) -> dict:
    """The columns that the ``file`` fields of ``row``, a row of ``record``, write. A body
    gives the id of a file, and a step gives the file as it reads it, with its id. Each
    file is one that ``get_file`` finds."""
    columns = {}
    for field in record.fields:
        if field.type == "file" and field.name in row:
            given = row[field.name]
            columns[field.name] = None
            if given:
                file_id = given
                if type(given) is dict:
                    file_id = given["id"]
                columns[field.name] = await get_file(session, app, field.name, file_id)
    return columns


def is_changed(value, stored) -> bool:
    """Whether a write of ``value`` changes ``stored``, what a column of a row holds.
    Python compares two times by their instant, and an int with a float by its value. A
    row reads a file as a new ``File``, so a file is the same when its id is."""
    if type(value) is File:
        return not stored or value.id != stored.id
    if type(stored) is list:
        return (value or []) != stored
    return value != stored


def select_rows(record: spec.Record, table: FromClause) -> Select:
    """A query of the rows of ``table``, the table of ``record`` or some of its rows. A
    ``user`` field gives the username of its account, in place of the id that the column
    holds."""
    users = {field.name for field in record.fields if field.type == "user"}
    columns = []
    for column in table.c:
        if column.name in users:
            username = select(Account.username).where(Account.id == column).scalar_subquery()
            columns.append(username.label(column.name))
        else:
            columns.append(column)
    return select(*columns)
