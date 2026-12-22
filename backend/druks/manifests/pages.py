"""The pages that Druks makes for an App file."""

import dataclasses
import sys
from types import ModuleType

import pydantic
import pydantic_core
from sqlalchemy import func, inspect, select

from druks import models, registry, ui
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.apps import App
from druks.db import db_session
from druks.durable import Run
from druks.exceptions import ObjectNotFound
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord

from . import actions, python_types, spec
from .datastructures import BodyEntry

# What a cell and the page of a row show for a file that someone deleted.
FILE_GONE = "The file is gone."


async def get_home_page(app: type[App], manifest: spec.App) -> ui.Page:
    """The home page of the App file of ``app``. It has one table for each record with
    a page for each row, in the order of the file. A table of a record that a workflow
    works on follows its rows and can have an add form. The ``columns`` of the record give
    the columns, as ``list_columns`` says, and ``get_cells`` gives the cells of a row.

    The page of a row shows the rows that it lists. The table here has only the rows of
    the record that no such page shows, and it goes when there are none. The form goes
    when the page of the owner row has it."""
    module = sys.modules[f"{app.package}.manifest"]
    records = {record.name: record for record in manifest.records}
    subjects = manifest.subjects
    records_with_pages = manifest.records_with_pages
    account_id = current_account_id.get()
    sections = []

    for record in manifest.records:
        if record.name not in records_with_pages:
            continue
        model = getattr(module, record.name)
        label = spec.make_label(record.name)
        columns = list_columns(record, subjects)
        owners = [
            owner
            for owner in manifest.records
            if owner.name in records_with_pages and owner.find_list_of(record)
        ]
        if owners:
            owner_links = [f"_{models.snake_name(owner.name)}_id" for owner in owners]
            statement = (
                select(model)
                .where(*[model.__table__.c[name].is_(None) for name in owner_links])
                .order_by(model.updated_at.desc(), model.id.desc())
                .limit(100)
            )
            rows = list(await db_session().scalars(statement))
        else:
            rows = await model.list_for_account(account_id)
        blocks = []
        if rows or not owners:
            blocks.append(
                await get_table(module, record, records, records_with_pages, columns, rows)
            )
        has_workflow = record.name in subjects

        if has_workflow and not any(
            find_owner_link(record, owner, manifest, records) for owner in owners
        ):
            blocks += await get_add_blocks(app, module, record, manifest, records, arguments={})
        if blocks:
            sections.append(
                ui.Section(
                    name=model.subject_type,
                    title=label,
                    follows=model if has_workflow else None,
                    blocks=blocks,
                )
            )
    workflows = {
        f"{app.name}.{workflow.name}": workflow
        for workflow in manifest.workflows
        if not workflow.record and workflow.runs.on_demand
    }
    if workflows:
        cards, signs_in = await get_workflow_cards(module, workflows, records)
        links = [
            ui.Link(
                f"Connect a {service.title} sign-in", url=getattr(app, service.slug).connect_url
            )
            for service in signs_in
        ]
        sections.append(ui.Section(name="workflows", title="Workflows", blocks=[*cards, *links]))
    return ui.Page(app.title, description=app.description, blocks=sections)


def find_owner_link(
    record: spec.Record, owner: spec.Record, manifest: spec.App, records: dict
) -> str | None:
    """The value of the add of ``record`` that puts the new row in the list of a row of
    ``owner``. An add with no such value makes a row that no row of ``owner`` lists."""
    if record.saves:
        return
    given = {entry.name for entry in actions.list_add_entries(record, manifest, records)}
    links = [
        field.name
        for field in record.fields
        if field.type == owner.name and not field.many and field.name in given
    ]
    # With two links to the owner, the add takes the list from the last one.
    return links[-1] if links else None


async def get_workflow_cards(module, workflows: dict, records: dict) -> tuple[list[ui.Card], list]:
    """A card for each of ``workflows``, a workflow with no record, by the kind of its
    runs. A workflow that does not run ``onDemand`` has no form, and its card says so. A
    card has the ``description`` of a Workflow file, the newest run of the workflow that
    the caller may see, and a form that starts it, with a field for each input, as
    ``get_form_field`` says. Its button is the ``label`` of the workflow. A form cannot
    give rows inside a row, so the card of a workflow whose start takes them says so.
    Also gives each service that the forms ask for a sign-in of, so the page can link
    to the sign-in. ``module`` holds the tables of the records of an App file."""
    services = {service.slug: service for service in registry.service_registry.declared()}
    account_id = current_account_id.get()
    account = await db_session().get(Account, account_id) if account_id else None
    latest = await Run.list_latest_for_workflows(db_session(), list(workflows), account, limit=1)
    cards = []
    signs_in = {}
    for kind, workflow in workflows.items():
        name = spec.make_label(workflow.name)
        [run] = latest.get(kind, [None])
        if run:
            facts = [
                ui.Fact("Latest run", ui.TextValue(run.state, link=ui.Link(url=f"/runs/{run.id}"))),
                ui.Fact("Started", ui.TimeValue(run.created_at)),
            ]
        else:
            facts = [ui.Fact("Latest run", ui.TextValue("No runs yet."))]
        blocks = [ui.Facts(facts)]
        entries = actions.list_start_entries(workflow, records)
        if not workflow.runs.on_demand:
            blocks.append(ui.Text("Druks starts it. It does not run on demand."))
        elif holds_rows_in_a_row(entries):
            blocks.append(ui.Text("Start it from Chat: a form cannot hold its inputs."))
        else:
            fields = []
            for entry in entries:
                if entry.declaration.type in services:
                    signs_in[entry.declaration.type] = services[entry.declaration.type]
                fields.append(await get_form_field(module, entry, records, services))
            blocks.append(
                ui.Form(
                    fields=fields,
                    action=ui.Action(
                        label=workflow.label or f"Start {name.lower()}",
                        operation=actions.get_start_operation(workflow),
                    ),
                )
            )
        cards.append(ui.Card(title=name, description=workflow.description or "", blocks=blocks))
    return cards, list(signs_in.values())


async def get_add_blocks(
    app: type[App],
    module,
    record: spec.Record,
    manifest: spec.App,
    records: dict,
    arguments: dict[str, str],
) -> list:
    """The form that adds a row of ``record``, with a field for each value of the body
    of its add, as ``get_form_field`` says, and under it a link that connects a sign-in
    for each service that the form asks for. A record with ``saves`` has no add. A form
    cannot give rows inside a row, so a record whose add takes them has no form: a form
    that leaves out a value would make an add that fails. The form sends ``arguments``
    as they are, and has no field for them."""
    if record.saves:
        return []
    entries = [
        entry
        for entry in actions.list_add_entries(record, manifest, records)
        if entry.name not in arguments
    ]
    if holds_rows_in_a_row(entries):
        return []
    services = {service.slug: service for service in registry.service_registry.declared()}
    signs_in = {
        entry.declaration.type: services[entry.declaration.type]
        for entry in entries
        if entry.declaration.type in services
    }
    label = spec.make_label(record.name)
    form = ui.Form(
        title=f"Add {label}",
        fields=[await get_form_field(module, entry, records, services) for entry in entries],
        action=ui.Action(
            label="Add",
            operation=actions.get_record_operation("add", record),
            arguments=arguments,
        ),
    )
    links = [
        ui.Link(f"Connect a {service.title} sign-in", url=getattr(app, service.slug).connect_url)
        for service in signs_in.values()
    ]
    return [form, *links]


async def get_form_field(module, entry: BodyEntry, records: dict, services: dict) -> ui.Field:
    """The field of a form for ``entry``, a value of the body of an add, an edit or a
    start, which starts with the ``default`` of the entry. A link to a row is a select of
    the keys of the rows of its record, a user is a select of the usernames of
    ``actions.list_users``, a sign-in is a select of the sign-ins of the
    caller, as ``get_sign_in_field`` says, a file is an upload, which starts empty, a list
    holds one value on each line, and a value with ``fields`` is a table of rows, as
    ``get_rows_field`` says. ``services`` gives each declared service by its slug."""
    declaration = entry.declaration
    default = entry.default
    shared = {
        "name": entry.name,
        "label": entry.label,
        "help_text": entry.help or "",
        "is_required": entry.is_required,
    }
    if declaration.fields:
        return await get_rows_field(module, entry, records, services, shared)
    if declaration.type in services:
        return await get_sign_in_field(services[declaration.type], shared, default or "")
    if declaration.type == "user":
        # The Workflows page has no module, because a Workflow file has no app.
        app = registry.get_app_by_module(module.__name__) if module else None
        users = await actions.list_users(db_session(), app)
        options = [ui.Option(user.username, value=user.username) for user in users]
        return ui.SelectField(**shared, options=options, value=default or "")
    if declaration.type == "file":
        return ui.UploadField(**shared)
    if declaration.many:
        values = "\n".join(str(each) for each in default or [])
        return ui.TextAreaField(**shared, is_list=True, value=values)
    if declaration.choices:
        options = [ui.Option(choice, value=choice) for choice in declaration.choices]
        return ui.SelectField(**shared, options=options, value=default or "")
    if declaration.type in records:
        # The check refuses a link to a row that holds a sign-in, so each row is for all.
        linked = getattr(module, declaration.type).__table__
        key = next(field.name for field in records[declaration.type].fields if field.key)
        keys = await db_session().scalars(select(linked.c[key]).order_by(linked.c[key]))
        options = [ui.Option(str(each), value=str(each)) for each in keys]
        return ui.SelectField(**shared, options=options, value=default or "")
    match declaration.type:
        case "markdown":
            return ui.TextAreaField(**shared, is_markdown=True, value=default or "")
        case "number":
            return ui.NumberField(
                **shared, minimum=declaration.minimum, maximum=declaration.maximum, value=default
            )
        case "boolean":
            # A required box must be ticked, and the box sends false as a value too.
            return ui.CheckboxField(**{**shared, "is_required": False}, value=bool(default))
        case "time":
            # The file gives a time as text, and the body reads one with no offset as UTC.
            python_type = python_types.value_type(declaration, records) | None
            time = pydantic.TypeAdapter(python_type).validate_python(default)
            return ui.DateTimeField(**shared, value=time)
        case "repository":
            return ui.TextField(**shared, placeholder="owner/name", value=default or "")
    return ui.TextField(**shared, value=default or "")


async def get_rows_field(
    module, entry: BodyEntry, records: dict, services: dict, shared: dict
) -> ui.RowsField:
    """A table of rows for ``entry``, a value with ``fields``, with a column for each of
    its fields, made as ``get_form_field`` makes a field, which starts empty. A value
    with no ``many`` holds one row. The rows start with the ``default`` of the entry.
    ``shared`` holds what each field of the form takes."""
    declaration = entry.declaration
    columns = [
        await get_form_field(
            module,
            BodyEntry(field.name, field, field.get_label(), field.help, field.is_required, None),
            records,
            services,
        )
        for field in declaration.fields
    ]
    rows = entry.default if declaration.many else [entry.default]
    return ui.RowsField(
        **shared,
        fields=columns,
        value=[row for row in rows or [] if row],
        max_rows=declaration.max_items,
        is_many=declaration.many,
    )


def holds_rows_in_a_row(entries: list[BodyEntry]) -> bool:
    """Whether a value of ``entries`` holds a field with ``fields`` of its own. A form
    cannot give rows inside a row."""
    return any(field.fields for entry in entries for field in entry.declaration.fields)


async def get_sign_in_field(service, shared: dict, value: str) -> ui.SelectField:
    """A select of the live sign-ins of the caller to ``service``, on the sign-in named
    ``value``. A body takes the login of a sign-in, so a sign-in with no login is no
    option. ``shared`` holds what each field of the form takes."""
    connections = await service.list_for_account(current_account_id.get())
    options = [
        ui.Option(connection.login, value=connection.login)
        for connection in connections
        if connection.login
    ]
    if not options:
        shared = {
            **shared,
            "help_text": f"You have no sign-in to {service.title} yet. Connect one below.",
        }
    return ui.SelectField(**shared, options=options, value=value)


def list_columns(record: spec.Record, subjects: set) -> list[str]:
    """The columns of the list of ``record``, by name: its ``columns``, or else its key,
    each other field that a list cell can show, in the order of the file, and
    ``status``. A markdown field has no cell, because a list cell holds one line. A
    record with no key field starts with ``key``, a name that no field takes: the row
    shows itself by its record and its id, and that cell links the row to its page. A
    record that no workflow works on, of the names in ``subjects``, has no runs, so it
    has no ``status``."""
    key = next((field.name for field in record.fields if field.key), None)
    if record.columns:
        columns = record.columns if key else ["key", *record.columns]
    else:
        shown = [
            field.name for field in record.fields if not field.key and field.type != "markdown"
        ]
        columns = [key or "key", *shown, "status"]
    if record.name in subjects:
        return columns
    return [name for name in columns if name != "status"]


async def get_table(
    module,
    record: spec.Record,
    records: dict,
    records_with_pages: set[str],
    columns: list[str],
    rows: list,
    title: str = "",
) -> ui.Table:
    """The table ``title`` of ``rows`` of ``record`` in ``columns``, with a cell of each
    row as ``get_cells`` says. Its column titles are the labels of the fields."""
    model = getattr(module, record.name)
    fields = {field.name: field for field in record.fields}
    lookups = await get_lookups(module, record, records, records_with_pages, columns, rows)
    label = spec.make_label(record.name)
    titles = {"status": "Status", "key": label}
    return ui.Table(
        title=title,
        columns=[
            ui.TableColumn(titles[name] if name in titles else fields[name].get_label())
            for name in columns
        ],
        rows=[
            ui.TableRow(
                get_cells(model, record, records, records_with_pages, columns, lookups, row)
            )
            for row in rows
        ],
        empty=ui.EmptyState(f"No {title or label} yet."),
    )


async def get_lookups(
    module,
    record: spec.Record,
    records: dict,
    records_with_pages: set[str],
    columns: list[str],
    rows: list,
) -> dict[str, dict]:
    """For each column of ``rows`` that is typed with a record, with ``user`` or with
    ``file``, what each of its cells shows, by the id of a row, of an account or of a
    file. A link holds the id of the linked row, so its cells show the key of that row,
    and the subject type of the row when it has a page. A ``many`` field
    holds no column, so its cells show the number of rows that name the row in the column
    ``_<record>_id``. A ``user`` field holds the id of an account, so its cells show the
    username. A ``file`` field gives the id of each file that is gone."""
    lookups = {}
    session = db_session()
    model = getattr(module, record.name)
    for field in record.fields:
        if field.name in columns and field.type == "file":
            ids = [file.id for row in rows if (file := read_value(model, field.name, row))]
            lookups[field.name] = set(
                await session.scalars(
                    select(FileRecord.id).where(
                        FileRecord.id.in_(ids), FileRecord.deleted_at.is_not(None)
                    )
                )
            )
            continue
        if field.name in columns and field.type == "user":
            ids = [read_value(model, field.name, row) for row in rows]
            usernames = await session.execute(
                select(Account.id, Account.username).where(Account.id.in_(ids))
            )
            lookups[field.name] = dict(usernames.all())
            continue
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
        subject_type = listed.subject_type if field.type in records_with_pages else None
        lookups[field.name] = {row_id: (str(key), subject_type) for row_id, key in keys.all()}
    return lookups


def get_cells(
    model,
    record: spec.Record,
    records: dict,
    records_with_pages: set[str],
    columns: list[str],
    lookups: dict,
    row,
) -> list:
    """The cells of ``row`` in ``columns``. A key opens the page of its row when it has
    one. This also applies to the key of a linked row."""
    fields = {field.name: field for field in record.fields}
    cells = []
    for name in columns:
        if name == "status":
            cells.append(ui.SubjectStatus(row))
            continue
        if name == "key" or fields[name].key:
            if record.name in records_with_pages:
                cells.append(ui.TextValue(row.key, link=ui.Link(subject=row)))
            elif name == "key":
                label = models.snake_name(record.name).replace("_", " ")
                cells.append(ui.TextValue(f"{label} {row.id}"))
            else:
                cells.append(ui.TextValue(str(row)))
            continue
        field = fields[name]
        if field.many and field.type in records:
            cells.append(ui.NumberValue(lookups[name].get(row.id, 0)))
        elif field.type in records:
            cells.append(get_link_cell(lookups[name], read_value(model, name, row)))
        elif field.type == "user":
            cells.append(ui.TextValue(lookups[name].get(read_value(model, name, row), "")))
        elif field.type == "approval":
            values = {column: read_value(model, column, row) for column in [name, *field.covers]}
            cells.append(get_value_cell(field, record.get_approval(field, values)))
        elif field.type == "file":
            file = read_value(model, name, row)
            if not file:
                cells.append(ui.TextValue(""))
            elif file.id in lookups[name]:
                cells.append(ui.TextValue(FILE_GONE))
            else:
                cells.append(ui.TextValue(file.name, link=ui.Link(url=file.url)))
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


def get_file_block(file: ui.FileSummary) -> ui.Image | ui.Video | ui.Link:
    """How the page of a row and an ask show a file: an image, an MP4 video, or else a
    link that opens it. The address is the route of the file, so only a person who can
    use its app opens it."""
    if file.content_type.startswith("image/") and file.content_type in INLINE_CONTENT_TYPES:
        return ui.Image(url=file.url, alternative_text=file.name)
    if file.content_type == "video/mp4":
        return ui.Video(url=file.url, title=file.name)
    return ui.Link(file.name, url=file.url)


def get_value_cell(field: spec.Field, value):
    """The cell of a field that holds its own value."""
    # False and 0 are values.
    # ast-grep-ignore: rule-2
    if value is None:
        return ui.TextValue("")
    if field.many:
        return ui.TextValue(", ".join(str(each) for each in value))
    match field.type:
        case "approval":
            return ui.TextValue(value["by"], description=value["at"])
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


def discover(app: type[App], manifest: spec.App) -> list[ModuleType]:
    """Import the modules of the package of ``app``, as ``App.discover`` does, then
    declare a row page for each record in ``manifest.records_with_pages``.
    A page of the package that names the record as its ``subject`` replaces that page.
    The package declares its pages when Druks imports
    it, so Druks declares its own after. A second discover declares nothing."""
    modules = super(app, app).discover()
    module = sys.modules[f"{app.package}.manifest"]
    claimed = {page.subject.subject_type for page in app.page_routes.all() if page.subject}
    records_with_pages = manifest.records_with_pages

    for record in manifest.records:
        model = getattr(module, record.name)
        if record.name not in records_with_pages or model.subject_type in claimed:
            continue

        async def read_row(row_id: int, record=record) -> ui.Page:
            return await get_record_page(app, manifest, record, row_id)

        # A page is named for its function, and Druks finds its app by its module.
        read_row.__name__ = model.subject_type
        read_row.__module__ = app.package
        ui.page(
            f"/{model.subject_type}/{{row_id}}",
            label=spec.make_label(record.name),
            subject=model,
        )(read_row)
    return modules


async def get_record_page(
    app: type[App], manifest: spec.App, record: spec.Record, row_id: int
) -> ui.Page:
    """The page of the row ``row_id`` of ``record``, for the caller. A row with a sign-in
    of another person is a row that does not exist. The first section shows the fields
    of the row, a card for each markdown and each file, and the rows that it lists.
    When a workflow works on the record, the section follows the row and shows its
    status, the question of an ``ask`` step and the latest runs. The page then has Remove.
    A file shows as ``get_file_block`` says, or as ``FILE_GONE``. A list of a record
    that a workflow works on has a section of its own, which follows the listed rows, with
    the form that adds a row to the list. Under the sections are the forms that edit the
    row and start each ``onDemand`` workflow on it, as ``get_edit_blocks`` and
    ``get_start_blocks`` say."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    row = await model.get_or_none(id=row_id)
    # A SQL expression has no truth value.
    # ast-grep-ignore: rule-2
    if not row or (model.owner_id is not None and row.owner_id != current_account_id.get()):
        raise ObjectNotFound(record.name, {"id": row_id})
    records = {each.name: each for each in manifest.records}
    subjects = manifest.subjects
    records_with_pages = manifest.records_with_pages
    label = spec.make_label(record.name)
    subject = row if record.name in subjects else None
    shown = [
        field.name
        for field in record.fields
        if field.type not in ("markdown", "file") and not (field.many and field.type in records)
    ]
    files = [field.name for field in record.fields if field.type == "file"]
    lookups = await get_lookups(
        module, record, records, records_with_pages, [*shown, *files], [row]
    )
    cells = get_cells(model, record, records, records_with_pages, shown, lookups, row)
    fields = {field.name: field for field in record.fields}
    facts = [ui.Fact("Status", ui.SubjectStatus(subject))] if subject else []

    for name, cell in zip(shown, cells, strict=True):
        facts.append(ui.Fact(fields[name].get_label(), cell))
    details = [ui.Facts(facts)] if facts else []

    for field in record.fields:
        value = None
        if field.type in ("markdown", "file"):
            value = read_value(model, field.name, row)
        if value and field.type == "markdown":
            details.append(ui.Card(title=field.get_label(), blocks=[ui.Markdown(value)]))
        elif value:
            shown_file = ui.Text(FILE_GONE)
            if value.id not in lookups[field.name]:
                shown_file = get_file_block(ui.FileSummary.model_validate(value))
            details.append(ui.Card(title=field.get_label(), blocks=[shown_file]))
    if subject:
        details.append(ui.GateControls(subject))
    lists = []
    for field in [field for field in record.fields if field.many and field.type in records]:
        table = await get_listed_table(module, record, field, records, manifest, row)
        if field.type not in subjects:
            details.append(table)
            continue
        listed = records[field.type]
        listed_blocks = [table]
        if owner_link := find_owner_link(listed, record, manifest, records):
            listed_blocks += await get_add_blocks(
                app, module, listed, manifest, records, arguments={owner_link: row.key}
            )
        lists.append(
            ui.Section(
                name=f"list_{field.name}",
                follows=getattr(module, listed.name),
                blocks=listed_blocks,
            )
        )
    if subject:
        details.append(await get_runs_table(app, manifest, model, row))
    blocks = [ui.Section(name="row", follows=subject, blocks=details), *lists]
    blocks += await get_edit_blocks(module, record, records, lookups, row)
    controls = []

    if subject:
        blocks += await get_start_blocks(app, module, record, manifest, records, row)
        controls.append(
            ui.Action(
                label="Remove",
                operation=actions.get_record_operation("remove", record),
                arguments={"row_id": str(row.id)},
                tone="danger",
                confirm=f"Remove {row.key}? Its runs that are still going stop.",
                link=ui.Link(url=f"/{app.name}"),
            )
        )
    return ui.Page(row.key, description=label, controls=controls, blocks=blocks)


async def get_listed_table(
    module, record: spec.Record, field: spec.Field, records: dict, manifest: spec.App, row
) -> ui.Table:
    """The table of the rows that the ``many`` field ``field`` of ``row`` lists, by id,
    in the columns of their record. The check refuses a field typed with a record whose
    key is a sign-in, so each listed row is for all."""
    listed_record = records[field.type]
    listed = getattr(module, field.type)
    table = listed.__table__
    statement = (
        select(listed)
        .where(table.c[f"_{models.snake_name(record.name)}_id"] == row.id)
        .order_by(table.c.id)
    )
    rows = list(await db_session().scalars(statement))
    columns = list_columns(listed_record, manifest.subjects)
    return await get_table(
        module,
        listed_record,
        records,
        manifest.records_with_pages,
        columns,
        rows,
        field.get_label(),
    )


async def get_runs_table(app: type[App], manifest: spec.App, model, row) -> ui.Table:
    """The latest ten runs of the workflows of the file on ``row``, newest first. Each
    opens its own page, which shows the whole run."""
    workflows = {f"{app.name}.{workflow.name}": workflow for workflow in manifest.workflows}
    runs = await Run.list_for_subject(
        db_session(), model.subject_type, str(row.id), workflows=list(workflows), limit=10
    )
    return ui.Table(
        title="Runs",
        columns=[ui.TableColumn("Workflow"), ui.TableColumn("State"), ui.TableColumn("Started")],
        rows=[
            ui.TableRow(
                [
                    ui.TextValue(
                        spec.make_label(workflows[run.kind].name),
                        link=ui.Link(url=f"/runs/{run.id}"),
                    ),
                    ui.TextValue(run.state),
                    ui.TimeValue(run.created_at),
                ]
            )
            for run in runs
        ],
        empty=ui.EmptyState("No runs yet."),
    )


async def get_edit_blocks(module, record: spec.Record, records: dict, lookups: dict, row) -> list:
    """The form that edits ``row``, with a field for each value of the body of the edit
    that starts with the value of the row, as ``get_form_field`` says. A link starts
    with the key of the linked row and a user with the username, found in ``lookups`` by
    their ids, and a sign-in with the name of the row. An upload cannot empty a field,
    so each ``file`` field that holds a file has a button that removes it. A record
    with no ``editable`` field has no edit."""
    entries = actions.list_edit_entries(record, records)
    if not entries:
        return []
    model = getattr(module, record.name)
    services = {service.slug: service for service in registry.service_registry.declared()}
    fields = []
    operation = actions.get_record_operation("edit", record)
    for entry in entries:
        value = read_value(model, entry.name, row)
        if entry.declaration.type in services:
            # The column holds the id of the sign-in, and the body takes its name.
            value = row.key
        elif entry.declaration.type in records:
            value = lookups[entry.name][value][0] if value in lookups[entry.name] else ""
        elif entry.declaration.type == "user":
            value = lookups[entry.name].get(value, "")
        elif entry.declaration.type == "file":
            # An upload starts empty, and an edit that leaves it out keeps the file.
            value = None
        starting = dataclasses.replace(entry, default=pydantic_core.to_jsonable_python(value))
        fields.append(await get_form_field(module, starting, records, services))
    removals = [
        ui.Action(
            label=f"Remove {entry.label.lower()}",
            operation=operation,
            arguments={"row_id": str(row.id), entry.name: None},
            tone="danger",
            confirm=f"Remove {file.name} from {row.key}?",
        )
        for entry in entries
        if entry.declaration.type == "file" and (file := read_value(model, entry.name, row))
    ]
    label = spec.make_label(record.name)
    return [
        ui.Form(
            title=f"Edit {label}",
            fields=fields,
            action=ui.Action(
                label="Save",
                operation=operation,
                arguments={"row_id": str(row.id)},
            ),
        ),
        *removals,
    ]


async def get_start_blocks(
    app: type[App], module, record: spec.Record, manifest: spec.App, records: dict, row
) -> list:
    """A form for each workflow of ``record`` that runs ``onDemand``, which starts it on
    ``row``, with a field for each input, as ``get_form_field`` says, and a link that
    connects a sign-in for each service that the forms ask for. Its button is the
    ``label`` of the workflow. An input named like a field takes the value of the row
    when the form leaves it empty. A form cannot give rows inside a row, so a workflow
    whose start takes them has no form."""
    services = {service.slug: service for service in registry.service_registry.declared()}
    field_names = {field.name for field in record.fields}
    blocks = []
    signs_in = {}
    for workflow in manifest.workflows:
        if workflow.record != record.name or not workflow.runs.on_demand:
            continue
        entries = actions.list_start_entries(workflow, records)
        if holds_rows_in_a_row(entries):
            continue
        fields = []
        for entry in entries:
            if entry.name in field_names:
                kept = "Leave it empty to keep the value of this row."
                entry = dataclasses.replace(entry, help=kept)
            if entry.declaration.type in services:
                signs_in[entry.declaration.type] = services[entry.declaration.type]
            fields.append(await get_form_field(module, entry, records, services))
        name = spec.make_label(workflow.name)
        blocks.append(
            ui.Form(
                title=name,
                fields=fields,
                action=ui.Action(
                    label=workflow.label or f"Start {name.lower()}",
                    operation=actions.get_start_operation(workflow),
                    arguments={"row_id": str(row.id)},
                ),
            )
        )
    links = [
        ui.Link(f"Connect a {service.title} sign-in", url=getattr(app, service.slug).connect_url)
        for service in signs_in.values()
    ]
    return [*blocks, *links]
