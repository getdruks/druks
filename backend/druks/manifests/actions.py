"""The actions that Druks makes for the records of an App file. Each action is a route
under ``/api/<app>/actions`` and a tool for agents."""

import json
import sys

import pydantic
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError

from druks import models
from druks.api.dependencies import SessionDep
from druks.apps import App

from . import loader, schemas


def get_routes(app: type[App], manifest: schemas.App) -> APIRouter:
    """The actions of the App file of ``app``: one add for each record that a workflow
    of the file works on. A record with ``saves`` has none, because only its events add
    rows. A record with a field typed with a service has none."""
    router = APIRouter(prefix="/actions")
    records = {record.name: record for record in manifest.records}
    subjects = {workflow.record for workflow in manifest.workflows}
    for record in manifest.records:
        has_service_field = any(
            field.type and field.type not in schemas.TYPES and field.type not in records
            for field in record.fields
        )
        if record.name in subjects and not record.saves and not has_service_field:
            declare_add(router, app, record, manifest, records)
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
        for link in links:
            # An empty text is a key too, and it names no row.
            # ast-grep-ignore: rule-2
            if row[link.name] is not None:
                linked = getattr(module, link.type).__table__
                linked_key = next(field.name for field in records[link.type].fields if field.key)
                # The key of a listed record is unique only among the rows of one owner
                # row, so a key can name more than one row.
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
                row[link.name] = row_ids[0]
                # A record that lists this record keeps its rows by this column.
                owner_link = f"_{models.snake_name(link.type)}_id"
                if owner_link in table.c:
                    row[owner_link] = row_ids[0]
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
