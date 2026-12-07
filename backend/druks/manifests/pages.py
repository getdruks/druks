"""The pages that Druks makes for an App file."""

import sys

from sqlalchemy import func, inspect, select

from druks import models, ui
from druks.accounts.context import current_account_id
from druks.apps import App
from druks.db import db_session

from . import schemas


async def get_home_page(app: type[App], manifest: schemas.App) -> ui.Page:
    """The home page of the App file of ``app``. It has one live table for each record
    that a workflow of the file works on, in the order of the file. The ``columns`` of
    the record give the columns, as ``list_columns`` says, and ``get_cells`` gives the
    cells of a row."""
    module = sys.modules[f"{app.package}.manifest"]
    records = {record.name: record for record in manifest.records}
    subjects = {workflow.record for workflow in manifest.workflows}
    account_id = current_account_id.get()
    sections = []
    for record in manifest.records:
        if record.name not in subjects:
            continue
        model = getattr(module, record.name)
        label = schemas.make_label(record.name)
        fields = {field.name: field for field in record.fields}
        columns = list_columns(record)
        rows = await model.list_for_account(account_id)
        lookups = await get_lookups(module, record, records, subjects, columns, rows)
        titles = {"status": "Status", "key": label}
        headers = [
            ui.TableColumn(titles[name] if name in titles else fields[name].get_label())
            for name in columns
        ]
        sections.append(
            ui.Section(
                name=model.subject_type,
                title=label,
                follows=model,
                blocks=[
                    ui.Table(
                        columns=headers,
                        rows=[
                            ui.TableRow(get_cells(model, record, records, columns, lookups, row))
                            for row in rows
                        ],
                        empty=ui.EmptyState(f"No {label} yet."),
                    )
                ],
            )
        )
    return ui.Page(app.name.replace("_", " "), description=app.description, blocks=sections)


def list_columns(record: schemas.Record) -> list[str]:
    """The columns of the list of ``record``, by name: its ``columns``, or else its key,
    each other field that a list cell can show, in the order of the file, and
    ``status``. A markdown field has no cell, because a list cell holds one line. A
    record with no key field starts with ``key``, a name that no field takes: the row
    shows itself by its record and its id, and that cell links the row to its page."""
    key = next((field.name for field in record.fields if field.key), None)
    if record.columns:
        return record.columns if key else ["key", *record.columns]
    shown = [field.name for field in record.fields if not field.key and field.type != "markdown"]
    return [key or "key", *shown, "status"]


async def get_lookups(
    module, record: schemas.Record, records: dict, subjects: set, columns: list[str], rows: list
) -> dict[str, dict]:
    """For each column of ``rows`` that is typed with a record, what each of its cells
    shows, by the id of a row. A link holds the id of the linked row, so its cells show
    the key of that row, and the subject type of the row when a workflow works on its
    record. A ``many`` field holds no column, so its cells show the number of rows that
    name the row in the column ``_<record>_id``."""
    lookups = {}
    session = db_session()
    model = getattr(module, record.name)
    for field in record.fields:
        if field.name not in columns or field.type not in records:
            continue
        listed = getattr(module, field.type)
        linked = listed.__table__
        if field.many:
            owner_link = linked.c[f"_{models.snake_name(record.name)}_id"]
            counts = await session.execute(
                select(owner_link, func.count())
                .where(owner_link.in_([row.id for row in rows]))
                .group_by(owner_link)
            )
            lookups[field.name] = dict(counts.all())
            continue
        ids = [read_value(model, field.name, row) for row in rows]
        linked_key = next(each.name for each in records[field.type].fields if each.key)
        keys = await session.execute(
            select(linked.c.id, linked.c[linked_key]).where(linked.c.id.in_(ids))
        )
        subject_type = listed.subject_type if field.type in subjects else None
        lookups[field.name] = {row_id: (str(key), subject_type) for row_id, key in keys.all()}
    return lookups


def get_cells(
    model, record: schemas.Record, records: dict, columns: list[str], lookups: dict, row
) -> list:
    """The cells of ``row`` in ``columns``. The key links the row to its page, and a link
    to a row of a record that a workflow works on links that row to its page."""
    fields = {field.name: field for field in record.fields}
    subject = ui.Follows(subject_type=model.subject_type, subject_id=str(row.id))
    cells = []
    for name in columns:
        if name == "status":
            cells.append(ui.SubjectStatus(subject))
            continue
        if name == "key" or fields[name].key:
            cells.append(ui.TextValue(row.key, link=ui.Link(subject=subject)))
            continue
        field = fields[name]
        if field.many and field.type in records:
            cells.append(ui.NumberValue(lookups[name].get(row.id, 0)))
        elif field.type in records:
            cells.append(get_link_cell(lookups[name], read_value(model, name, row)))
        else:
            cells.append(get_value_cell(field, read_value(model, name, row)))
    return cells


def get_link_cell(lookup: dict, row_id: int | None) -> ui.TextValue:
    """The cell of a link to the row ``row_id``: the key of the row."""
    if row_id not in lookup:
        return ui.TextValue("")
    key, subject_type = lookup[row_id]
    if not subject_type:
        return ui.TextValue(key)
    linked = ui.Follows(subject_type=subject_type, subject_id=str(row_id))
    return ui.TextValue(key, link=ui.Link(subject=linked))


def get_value_cell(field: schemas.Field, value):
    """The cell of a field that holds its own value."""
    # False and 0 are values.
    # ast-grep-ignore: rule-2
    if value is None:
        return ui.TextValue("")
    if field.many:
        return ui.TextValue(", ".join(str(each) for each in value))
    match field.type:
        case "boolean":
            return ui.TextValue("Yes" if value else "No")
        case "number":
            return ui.NumberValue(value)
        case "time":
            return ui.TimeValue(value)
    return ui.TextValue(value)


def read_value(model, name: str, row):
    """The value of the field ``name`` of ``row``. Python knows a column by another name
    than the field, as ``loader.declare_records`` says."""
    return getattr(row, inspect(model).get_property_by_column(model.__table__.c[name]).key)
