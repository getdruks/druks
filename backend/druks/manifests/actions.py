"""The actions that Druks makes for the records of an App file. Each action is a route
under ``/api/<app>/actions`` and a tool for agents."""

import json
import sys
from types import ModuleType

import pydantic
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import Table, delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import models
from druks.api.dependencies import SessionDep
from druks.apps import App

from . import loader, schemas


class Edit(pydantic.BaseModel):
    """The body of an edit. It refuses a field that is not editable. If the edit
    dropped that field, the caller would think that the edit wrote it."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True, extra="forbid")


def get_routes(app: type[App], manifest: schemas.App) -> APIRouter:
    """The actions of the App file of ``app``. A record that a workflow of the file works
    on has an add and a remove. A record with ``saves`` has no add, because only its
    events add rows. A record with an ``editable`` field has an edit. A record with a
    field typed with a service has no action, because its rows hold a sign-in. A record
    that lists it has no remove, because the remove would delete those rows too."""
    router = APIRouter(prefix="/actions")
    records = {record.name: record for record in manifest.records}
    subjects = {workflow.record for workflow in manifest.workflows}
    signed_in = {
        record.name
        for record in manifest.records
        if any(
            field.type and field.type not in schemas.TYPES and field.type not in records
            for field in record.fields
        )
    }

    def lists_a_sign_in(record: schemas.Record) -> bool:
        # The check refuses a circle of lists, so the walk ends.
        return any(
            field.type in signed_in or lists_a_sign_in(records[field.type])
            for field in record.fields
            if field.many and field.type in records
        )

    for record in manifest.records:
        if record.name in signed_in:
            continue
        if record.name in subjects and not record.saves:
            declare_add(router, app, record, manifest, records)
        # The rows that a `many` field lists are rows of their own, so the edit of the
        # row that lists them does not write them.
        editable = [
            field
            for field in record.fields
            if field.editable and not (field.many and field.type in records)
        ]
        if editable:
            declare_edit(router, app, record, editable, records)
        if record.name in subjects and not lists_a_sign_in(record):
            declare_remove(router, app, record, records)
    return router


def declare_add(
    router: APIRouter,
    app: type[App],
    record: schemas.Record,
    manifest: schemas.App,
    records: dict[str, schemas.Record],
) -> None:
    """Declare on ``router`` the route that adds a row of ``record``. Its body is the key
    of the record and the inputs of each workflow that runs ``onRecordAdd`` on it. An
    input is required when one of these workflows requires it."""
    module = sys.modules[f"{app.package}.manifest"]
    table = getattr(module, record.name).__table__
    key = next((field for field in record.fields if field.key), None)
    entries = [
        entry
        for workflow in manifest.workflows
        if workflow.record == record.name and workflow.runs.on_record_add
        for entry in workflow.inputs
    ]
    fields = {field.name: field for field in record.fields}
    body = {key.name: (loader.value_type(key, records), ...)} if key else {}
    for entry in entries:
        # The value of an input named like a field goes to that field, so it takes the
        # type of the field.
        declaration = fields.get(entry.name, entry)
        # An add makes one row, so it takes no rows of a record.
        if entry.name in body or (declaration.many and declaration.type in records):
            continue
        python_type = loader.value_type(declaration, records)
        same_name = [other for other in entries if other.name == entry.name]
        if all(other.optional for other in same_name):
            default = next(
                (other.default for other in same_name if "default" in other.model_fields_set),
                None,
            )
            # Pydantic does not convert a default, and the file gives a time as a text.
            body[entry.name] = (
                python_type | None,
                pydantic.TypeAdapter(python_type | None).validate_json(json.dumps(default)),
            )
        else:
            body[entry.name] = (python_type, ...)
    body_model = loader.create_model(
        f"add_{models.snake_name(record.name)}", body, loader.ManifestInput
    )
    links = [
        field
        for field in record.fields
        if field.type in records and not field.many and field.name in body
    ]

    async def add(values: body_model, session: SessionDep) -> dict:
        given = values.model_dump()
        # An input that is no field is checked and not kept.
        row = {name: value for name, value in given.items() if name in fields}
        row |= await get_link_columns(session, module, table, links, records, row)
        try:
            async with session.begin_nested():
                row_id = await session.scalar(insert(table).values(row).returning(table.c.id))
        except IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"A {record.name} with the key '{given[key.name]}' exists. Give another key.",
            ) from error
        added = await session.get(getattr(module, record.name), row_id)
        return {"id": added.id, "key": added.key}

    add.__doc__ = " ".join(filter(None, [f"Add a {record.name}.", record.description]))
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/add",
        add,
        methods=["POST"],
        status_code=status.HTTP_201_CREATED,
        operation_id=f"add_{models.snake_name(record.name)}",
        tags=["agent"],
    )


def declare_edit(
    router: APIRouter,
    app: type[App],
    record: schemas.Record,
    editable: list[schemas.Field],
    records: dict[str, schemas.Record],
) -> None:
    """Declare on ``router`` the route that edits the ``editable`` fields of a row of
    ``record``. Each field of the body is optional. A field that the call leaves out
    keeps its value, and a field given as null becomes empty. A key cannot be empty."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    table = model.__table__
    body = {}
    for field in editable:
        python_type = loader.value_type(field, records)
        body[field.name] = (python_type if field.key else python_type | None, None)
    body_model = loader.create_model(f"edit_{models.snake_name(record.name)}", body, Edit)
    links = [field for field in editable if field.type in records and not field.many]

    async def edit(row_id: int, values: body_model, session: SessionDep) -> dict:
        existing = await session.get(model, row_id)
        if not existing:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                f"Druks has no {record.name} with the id {row_id}. Give the id of a row.",
            )
        given = values.model_dump(exclude_unset=True)
        row = given | await get_link_columns(session, module, table, links, records, given)
        old_key = str(existing)
        if row:
            try:
                async with session.begin_nested():
                    await session.execute(update(table).where(table.c.id == row_id).values(row))
            except IntegrityError as error:
                key = next(field.name for field in record.fields if field.key)
                if key in given:
                    conflict = (
                        f"A {record.name} with the key '{given[key]}' exists. Give another key."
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
        return {"id": row_id}

    edit.__doc__ = " ".join(filter(None, [f"Edit a {record.name}.", record.description]))
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/{{row_id}}/edit",
        edit,
        methods=["POST"],
        operation_id=f"edit_{models.snake_name(record.name)}",
        tags=["agent"],
    )


def declare_remove(
    router: APIRouter, app: type[App], record: schemas.Record, records: dict[str, schemas.Record]
) -> None:
    """Declare on ``router`` the route that removes a row of ``record``. Postgres also
    deletes the rows that the row lists, and empties each link to the row. The remove
    first cancels the live runs of the row and of each row that Postgres deletes with
    it. DBOS cancels a run at once, outside the transaction of the delete, so a run
    stays cancelled when the delete fails."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)

    async def remove(row_id: int, session: SessionDep) -> None:
        row = await session.get(model, row_id)
        if not row:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                f"Druks has no {record.name} with the id {row_id}. Give the id of a row.",
            )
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
        await session.execute(delete(model.__table__).where(model.__table__.c.id == row_id))

    remove.__doc__ = " ".join(filter(None, [f"Remove a {record.name}.", record.description]))
    router.add_api_route(
        f"/records/{models.snake_name(record.name)}/{{row_id}}",
        remove,
        methods=["DELETE"],
        status_code=status.HTTP_204_NO_CONTENT,
        operation_id=f"remove_{models.snake_name(record.name)}",
        tags=["agent"],
    )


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
            linked = getattr(module, link.type).__table__
            linked_key = next(field.name for field in records[link.type].fields if field.key)
            # The key of a listed record is unique only among the rows of one owner row,
            # so a key can name more than one row.
            row_ids = (
                await session.scalars(
                    select(linked.c.id).where(linked.c[linked_key] == row[link.name]).limit(2)
                )
            ).all()
            if len(row_ids) != 1:
                found = "more than one row" if row_ids else "no row"
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"The field '{link.name}' gives the key '{row[link.name]}', and it "
                    f"names {found} of '{link.type}'. Give the key of one row.",
                )
            row_id = row_ids[0]
        columns[link.name] = row_id
        owner_link = f"_{models.snake_name(link.type)}_id"
        if owner_link in table.c:
            columns[owner_link] = row_id
    return columns
