"""The pages that Druks makes for an App file."""

import dataclasses
import sys
from collections.abc import Iterator, Sequence
from datetime import datetime
from types import ModuleType

import pydantic
import pydantic_core
from sqlalchemy import CTE, Select, Subquery, Text, case, cast, func, literal, null, select
from sqlalchemy.orm import load_only, raiseload, selectinload
from sqlalchemy.sql import ColumnElement

from druks import models, registry, ui
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.apps import App
from druks.db import db_session
from druks.durable.enums import STOPPED_STATES, RunState
from druks.durable.models import AgentCall, Run
from druks.durable.reads import get_workflow_label
from druks.durable.schemas import get_display_label
from druks.exceptions import ObjectNotFound
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord
from druks.ui.blocks import get_markdown_link
from druks.ui.page import PageFunction, PageRoute

from . import actions, python_types, spec
from .datastructures import BodyEntry
from .models import read_value
from .schemas import HomePage, RecordPage, RefreshedPage

# What a cell and the page of a row show for a file that someone deleted.
FILE_GONE = "The file is gone."


async def get_home_page(app: type[App], manifest: spec.App) -> ui.Page:
    """The home page of the App file of ``app``. Overview holds the workflows that
    a person starts without a row. Above them it shows questions for the
    caller and the rows whose work failed. With one list and no such workflow,
    the home page opens the only row that the caller sees, or shows the list
    otherwise."""
    records = {record.name: record for record in manifest.records}
    lists = manifest.list_names

    if lists and not manifest.has_overview:
        return await get_list_page(app, manifest, records[lists[0]], is_home=True)

    sections = []
    if manifest.has_overview:
        questions, failures = await get_overview_rows(app, manifest)
        blocks = []

        for title, detail, rows in (
            ("Needs you", "Question", questions),
            ("Failed", "Reason", failures),
        ):
            if rows:
                blocks.append(
                    ui.Table(
                        title=title,
                        columns=[
                            ui.TableColumn(""),
                            ui.TableColumn(detail),
                            ui.TableColumn("Since"),
                            ui.TableColumn("", align="end"),
                        ],
                        rows=rows,
                    )
                )
        sections.append(
            ui.Section(name="attention", blocks=blocks or [ui.Text("Nothing waits for you.")])
        )

    workflows = manifest.overview_workflows
    if workflows:
        module = sys.modules[f"{app.package}.manifest"]
        cards, signs_in = await get_workflow_cards(module, workflows, records)
        links = [
            ui.Link(
                f"Connect a {service.title} sign-in", url=getattr(app, service.slug).connect_url
            )
            for service in signs_in
        ]
        sections.append(ui.Section(name="workflows", title="Workflows", blocks=[*cards, *links]))
    if manifest.has_overview:
        return RefreshedPage("Overview", description=app.description, blocks=sections)
    return ui.Page(app.title, description=app.description, blocks=sections)


async def get_row_work(
    app: type[App], subject_types: Sequence[str], *, row_id: int | None = None
) -> Subquery:
    """The rows that need the caller or have stopped. A question for someone else
    still takes precedence over a failure on the same row."""
    account = None
    if account_id := current_account_id.get():
        account = await db_session().get(Account, account_id)
    identities = None
    if row_id:
        identities = [(subject_type, str(row_id)) for subject_type in subject_types]
    driving = Run.get_driving_runs(
        [workflow.kind for workflow in app.workflows.all()], account, identities=identities
    )
    return (
        select(driving)
        .where(
            driving.c.subject_type.in_(subject_types),
            driving.c.needs_answer | driving.c.state.in_(STOPPED_STATES),
        )
        .subquery()
    )


def list_owners(manifest: spec.App, record: spec.Record) -> Iterator[tuple[spec.Record, str]]:
    """Each record that can list this row and the column that identifies its owner."""
    for owner in manifest.records:
        if owner.find_list_of(record):
            yield owner, f"_{models.snake_name(owner.name)}_id"


def get_page_records(
    module: ModuleType, manifest: spec.App
) -> dict[type[models.StoredSubject], spec.Record]:
    """The records whose rows have pages, keyed by their table class."""
    names = manifest.records_with_pages
    return {
        getattr(module, record.name): record for record in manifest.records if record.name in names
    }


def has_no_row_page(work: CTE | Subquery, subject_types: Sequence[str]) -> ColumnElement[bool]:
    """The dock and Overview use this rule to count the same questions without a row page."""
    return work.c.subject_id.is_(None) | work.c.subject_type.not_in(subject_types)


@dataclasses.dataclass(frozen=True)
class RowNeedingAttention:
    """A visible row with a question for the caller or work that failed."""

    row: models.StoredSubject
    title: str
    needs_answer: bool
    since: datetime
    run: Run


async def list_rows_needing_attention(
    app: type[App], manifest: spec.App
) -> list[RowNeedingAttention]:
    """The rows that need the caller, longest wait first, and the rows that failed.
    Each title starts with the title of the row that lists it, if one does.
    Only the work that gives a row its status counts. Skip a row whose
    question waits for someone else. Work can outlive a row, so include
    only rows that the caller can still open."""
    session = db_session()
    module = sys.modules[f"{app.package}.manifest"]
    records = get_page_records(module, manifest)
    work = await get_row_work(app, [model.subject_type for model in records])
    since = case((work.c.needs_answer, work.c.input_requested_at), else_=work.c.updated_at)
    statement = (
        select(work.c.subject_type, work.c.subject_id, work.c.needs_answer, since, Run)
        .join_from(work, Run, Run.id == work.c.run_id)
        .options(
            raiseload("*"),
            load_only(Run.kind, Run.state, Run.failure),
            selectinload(Run.agent_calls).load_only(AgentCall.last_error),
        )
        .order_by(since, work.c.run_id)
    )
    results = (await session.execute(statement)).all()
    ids = {}
    for subject_type, subject_id, *_ in results:
        ids.setdefault(subject_type, []).append(int(subject_id))

    visible_rows = {}
    for model, record in records.items():
        if model.subject_type not in ids:
            continue
        statement = model._select_for_account(current_account_id.get()).where(
            model.id.in_(ids[model.subject_type])
        )
        owners = list(list_owners(manifest, record))
        for owner, column in owners:
            parent = getattr(module, owner.name)
            statement = statement.add_columns(parent).outerjoin_from(
                model, parent, parent.id == getattr(model, column)
            )
        for row, *parents in await session.execute(statement):
            labels = [
                get_row_title(owner, parent)
                for (owner, _), parent in zip(owners, parents, strict=True)
                if parent
            ]
            visible_rows[model.subject_type, str(row.id)] = row, " / ".join([*labels, row.key])

    rows = []
    for subject_type, subject_id, needs_answer, moment, run in results:
        if (subject_type, subject_id) in visible_rows:
            row, title = visible_rows[subject_type, subject_id]
            rows.append(RowNeedingAttention(row, title, needs_answer, moment, run))
    return rows


async def get_overview_rows(
    app: type[App], manifest: spec.App
) -> tuple[list[ui.TableRow], list[ui.TableRow]]:
    """The "Needs you" table lists questions for the caller, longest wait first.
    Review opens the row. Each question without a row page links to its run.
    The "Failed" table shows when work stopped on each row and the reason, if known."""
    questions = []
    failures = []

    for item in await list_rows_needing_attention(app, manifest):
        link = ui.Link(subject=item.row)
        if item.needs_answer:
            questions.append((item.since, item.run.id, item.title, item.run.workflow, link))
        else:
            failures.append(
                ui.TableRow(
                    [
                        ui.TextValue(item.title),
                        ui.TextValue(item.run.failure_message or ""),
                        ui.TimeValue(item.since),
                        ui.TextValue("Open", link=link),
                    ]
                )
            )

    session = db_session()
    module = sys.modules[f"{app.package}.manifest"]
    records = get_page_records(module, manifest)
    subject_types = [model.subject_type for model in records]
    account_id = current_account_id.get()
    account = await session.get(Account, account_id) if account_id else None
    open_work = (
        Run.get_open_subjects(
            workflows=[workflow.kind for workflow in app.workflows.all()],
            states=(RunState.PARKED,),
            include_subjectless=True,
            account=account,
        )
        .order_by(None)
        .subquery()
    )
    statement = select(
        open_work.c.input_requested_at,
        open_work.c.run_id,
        open_work.c.subject_key,
        open_work.c.kind,
    ).where(open_work.c.needs_answer, has_no_row_page(open_work, subject_types))

    for moment, run_id, key, kind in await session.execute(statement):
        title = key or get_display_label(kind)
        link = ui.Link(url=f"/runs/{run_id}")
        questions.append((moment, run_id, title, app.workflows.get(kind), link))

    question_rows = [
        ui.TableRow(
            [
                ui.TextValue(title),
                ui.TextValue(get_workflow_label(workflow)),
                ui.TimeValue(moment),
                ui.TextValue("Review", link=link),
            ]
        )
        for moment, _, title, workflow, link in sorted(questions)
    ]
    return question_rows, failures


def _pages_by_path(pages: Sequence[PageRoute]) -> dict[str, PageRoute]:
    return {page.route: page for page in pages}


def get_list_link(app: type[App], record: spec.Record) -> ui.Link:
    """Open the page at the list path, also when the package declares it.
    The list stays open even when the caller sees only one row."""
    path = f"/{models.snake_name(record.name)}"
    page = _pages_by_path(app.page_routes.all())[path]
    return ui.Link(page.label, page=page.name)


def get_page_counts(app: type[App], waiting: CTE, account_id: str) -> list[Select]:
    """Count distinct visible rows on each page of the app.
    Each question without a row page counts on the home page of the app."""
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    home = f"/{app.name}"
    records = get_page_records(module, manifest)
    subject_types = [model.subject_type for model in records]

    def list_path(record: spec.Record):
        if record.name in manifest.list_names:
            link = get_list_link(app, record)
            return literal(link.get_address(app.name, app.page_routes.all()))
        table = getattr(module, record.name).__table__
        paths = []

        for owner, column in list_owners(manifest, record):
            parent = getattr(module, owner.name).__table__
            paths.append(
                select(list_path(owner)).where(parent.c.id == table.c[column]).scalar_subquery()
            )
        return func.coalesce(*paths) if paths else null()

    counts = [
        select(literal(app.name), literal(home), func.count())
        .where(
            waiting.c.app == app.name,
            has_no_row_page(waiting, subject_types),
        )
        .having(func.count() > 0)
    ]
    for model, record in records.items():
        page = func.coalesce(list_path(record), home).label("page")
        rows = (
            model._select_for_account(account_id)
            .with_only_columns(model.id, page)
            .join(waiting, waiting.c.subject_id == cast(model.id, Text))
            .where(waiting.c.app == app.name, waiting.c.subject_type == model.subject_type)
            .subquery()
        )
        counts.append(
            select(literal(app.name), rows.c.page, func.count(rows.c.id.distinct())).group_by(
                rows.c.page
            )
        )
    return counts


async def get_list_page(
    app: type[App], manifest: spec.App, record: spec.Record, *, is_home: bool = False
) -> ui.Page:
    """The list of ``record`` shows at most 100 rows that the caller sees.
    Questions for the caller come first, then failures, then the other rows.
    Each group shows the newest movement first.
    A table of a record that a workflow works on follows its rows
    and can have an add form. The ``columns`` of the record give the columns, as
    ``list_columns`` says, and ``get_cells`` gives the cells of a row.

    The page of a row shows the rows that it lists. The list page includes those
    rows too. The header links to the add page if it exists. Only the home page
    opens the row when the caller sees exactly one."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    account_id = current_account_id.get()
    work = await get_row_work(app, [model.subject_type])
    priority = case((work.c.needs_answer, 0), (work.c.run_id.is_not(None), 1), else_=2)
    statement = model._select_board(account_id, priority).outerjoin(
        work, work.c.subject_id == cast(model.id, Text)
    )
    # An extra row means the board stream can miss a change to the list.
    rows = list(await db_session().scalars(statement.limit(models.BOARD_LIMIT + 1)))
    if is_home and len(rows) == 1:
        [row] = rows
        return HomePage(row.key, redirect=ui.Link(subject=row))

    controls = []
    pages = _pages_by_path(app.page_routes.all())

    if page := pages.get(f"/{models.snake_name(record.name)}/add"):
        controls.append(ui.Link(page.label, page=page.name, tone="primary"))
    records = {each.name: each for each in manifest.records}
    subjects = manifest.subjects
    page = RefreshedPage if len(rows) > models.BOARD_LIMIT else ui.Page
    rows = rows[: models.BOARD_LIMIT]
    table = await get_table(module, record, records, manifest, list_columns(record, subjects), rows)
    section = ui.Section(
        name=model.subject_type,
        follows=model if record.name in subjects else None,
        blocks=[table],
    )
    return page(
        record.get_list_label(),
        description=record.description or "",
        controls=controls,
        blocks=[section],
    )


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


async def get_workflow_cards(
    module, workflows: Sequence[spec.AppWorkflow | spec.Workflow], records: dict
) -> tuple[list[ui.Card], list]:
    """A card for each of ``workflows``, a workflow with no record.
    A workflow that does not run ``onDemand`` has no form, and its card says so. A
    card has the ``description`` of a Workflow file and a form that starts it, with
    a field for each input, as ``get_form_field`` says. Its button is the ``label``
    of the workflow. A form cannot give rows inside a row, so the card of a
    workflow whose start takes them says so.
    Also gives each service that the forms ask for a sign-in of, so the page can link
    to the sign-in. ``module`` holds the tables of the records of an App file."""
    services = {service.slug: service for service in registry.service_registry.declared()}
    cards = []
    signs_in = {}
    for workflow in workflows:
        name = spec.make_label(workflow.name)
        blocks = []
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
    *,
    is_add_page: bool = False,
) -> list:
    """The form that adds a row of ``record``, with a field for each value of the body
    of its add, as ``get_form_field`` says, and under it a link that connects a sign-in
    for each service that the form asks for. A record with ``saves`` has no add. A form
    cannot give rows inside a row, so a record whose add takes them has no form: a form
    that leaves out a value would make an add that fails. The form sends ``arguments``
    as they are, and has no field for them.

    On the add page the button goes in the header and opens the list after the add.
    On the page of an owner row the form goes under the table."""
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
    title = f"Add {record.get_label().lower()}"
    fields = [await get_form_field(module, entry, records, services) for entry in entries]
    operation = actions.get_record_operation("add", record)

    if is_add_page:
        action = ui.Action(
            label=title, operation=operation, tone="primary", link=get_list_link(app, record)
        )
        form = ui.Form(layout="inplace", fields=fields, action=action)
    else:
        action = ui.Action(label="Add", operation=operation, arguments=arguments)
        form = ui.Form(title=title, fields=fields, action=action)
    return [form, *list_sign_in_links(app, entries, services)]


def list_sign_in_links(app: type[App], entries: list[BodyEntry], services: dict) -> list[ui.Link]:
    """One sign-in link for each type in ``entries`` that names a service in ``services``."""
    signs_in = {
        entry.declaration.type: services[entry.declaration.type]
        for entry in entries
        if entry.declaration.type in services
    }
    return [
        ui.Link(f"Connect a {service.title} sign-in", url=getattr(app, service.slug).connect_url)
        for service in signs_in.values()
    ]


async def get_form_field(module, entry: BodyEntry, records: dict, services: dict) -> ui.Field:
    """The field of a form for ``entry``, a value of the body of an add, an edit or a
    start, which starts with the ``default`` of the entry. A link to a row is a select.
    It shows the title of each row, or its key if the title is absent or empty.
    A user is a select of the usernames of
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
        title_column = null()
        if title := records[declaration.type].title_field:
            title_column = linked.c[title.name]
        rows = await db_session().execute(
            select(linked.c[key], title_column).order_by(linked.c[key])
        )
        options = [ui.Option(title or str(key), value=str(key)) for key, title in rows]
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
    ``status``. A title field comes first and replaces the key in either case.
    A markdown field has no cell, because a list cell holds one line. A record with
    no key or title field starts with ``key``, a name that no field takes. The row
    shows itself by its record and its id, and that cell links the row to its page.
    A record outside ``subjects`` has no runs, so it has no ``status``."""
    key = next((field.name for field in record.fields if field.key), None)
    if record.columns:
        columns = record.columns if key else ["key", *record.columns]
    else:
        shown = [
            field.name for field in record.fields if not field.key and field.type != "markdown"
        ]
        columns = [key or "key", *shown, "status"]
    if title := record.title_field:
        replaced = {title.name, key or "key"}
        columns = [title.name, *(name for name in columns if name not in replaced)]
    if record.name in subjects:
        return columns
    return [name for name in columns if name != "status"]


async def get_table(
    module,
    record: spec.Record,
    records: dict,
    manifest: spec.App,
    columns: list[str],
    rows: list,
    list_field: spec.Field | None = None,
) -> ui.Table:
    """A table of ``record``. On the page of an owner, ``list_field`` names the table
    and each row shows the fields outside the columns in its detail. A row with
    a title field omits the key field from the detail."""
    model = getattr(module, record.name)
    records_with_pages = manifest.records_with_pages
    fields = {field.name: field for field in record.fields}
    title = ""
    detail_names = []
    if list_field:
        title = list_field.get_label()
        title_field = record.title_field
        detail_names = [
            name
            for name, field in fields.items()
            if name not in columns and not (field.key and title_field)
        ]
        if title_field:
            heading = title_field.name
        else:
            heading = next((field.name for field in record.fields if field.key), "key")
        pages = registry.get_app(manifest.name).page_routes.all()
    names = [*columns, *detail_names]
    lookups = await get_lookups(module, record, records, records_with_pages, names, rows)
    table_rows = []
    for row in rows:
        values = get_cells(model, record, records, records_with_pages, names, lookups, row)
        key = ""
        parts = []
        if list_field:
            key = str(row.id)
            cells = dict(zip(names, values, strict=True))
            parts.append(f"## {get_detail_text(cells[heading].text)}")
            for name in detail_names:
                field = fields[name]
                if value := get_detail_value(field, cells[name], manifest.name, pages):
                    parts.extend([f"### {get_detail_text(field.get_label())}", value])
            values = [cells[name] for name in columns]
        table_rows.append(ui.TableRow(values, key=key, detail="\n\n".join(parts)))
    label = record.get_label()
    titles = {"status": "Status", "key": label}
    return ui.Table(
        title=title,
        columns=[
            ui.TableColumn(titles[name] if name in titles else fields[name].get_label())
            for name in columns
        ],
        rows=table_rows,
        empty=ui.EmptyState(f"No {title or label} yet."),
    )


def get_detail_value(field: spec.Field, cell: ui.Value, app: str, pages: Sequence) -> str:
    if field.type == "markdown":
        return cell.text
    if cell.value == "text" and cell.link:
        return get_detail_text(cell.text, cell.link.get_address(app, pages))
    return get_detail_text(cell.to_markdown())


def get_detail_text(text: str, address: str = "") -> str:
    """Keep plain words literal in a Markdown panel. A dashboard link works
    even when the installation has no public address."""
    marks = r"\`*_<>#|~"
    if not address:
        marks += "[]"
    words = text.translate(str.maketrans({mark: f"\\{mark}" for mark in marks}))
    return get_markdown_link(words, address)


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
    file. A link holds the id of the linked row. Its cell needs the title or key and
    the subject type when the row has a page. An edit needs the key. A ``many`` field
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
        title_column = null()
        if title := records[field.type].title_field:
            title_column = linked.c[title.name]
        keys = await session.execute(
            select(linked.c.id, linked.c[linked_key], title_column).where(linked.c.id.in_(ids))
        )
        subject_type = listed.subject_type if field.type in records_with_pages else None
        lookups[field.name] = {
            row_id: (str(key), subject_type, title) for row_id, key, title in keys
        }
    return lookups


def get_row_title(record: spec.Record, row) -> str:
    """A row without a page or key needs a name when its title is empty."""
    if any(field.key for field in record.fields):
        return str(row)
    label = models.snake_name(record.name).replace("_", " ")
    title = record.title_field
    value = title and read_value(type(row), title.name, row)
    return value or f"{label} {row.id}"


def get_cells(
    model,
    record: spec.Record,
    records: dict,
    records_with_pages: set[str],
    columns: list[str],
    lookups: dict,
    row,
) -> list:
    """The cells of ``row`` in ``columns``. A title or key opens the page of its row
    when it has one. This also applies to the title or key of a linked row."""
    fields = {field.name: field for field in record.fields}
    cells = []
    for name in columns:
        if name == "status":
            cells.append(ui.SubjectStatus(row))
            continue
        if name == "key" or fields[name].key or fields[name].title:
            if record.name in records_with_pages:
                cells.append(ui.TextValue(row.key, link=ui.Link(subject=row)))
            else:
                cells.append(ui.TextValue(get_row_title(record, row)))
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
    """The cell of a link to the row ``row_id``: the title or key of the row."""
    if row_id not in lookup:
        return ui.TextValue("")
    key, subject_type, title = lookup[row_id]
    text = title or key
    if not subject_type:
        return ui.TextValue(text)
    linked = ui.Follows(subject_type=subject_type, subject_id=str(row_id))
    return ui.TextValue(text, link=ui.Link(subject=linked))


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


def discover(app: type[App], manifest: spec.App) -> list[ModuleType]:
    """Import the modules of the package of ``app``, as ``App.discover`` does, then
    declare a row page for each record in ``manifest.records_with_pages``.
    A page of the package that names the record as its ``subject`` replaces that page.
    The package declares its pages when Druks imports
    it, so Druks declares its own after. A second discover declares nothing.

    Declare Overview when the app has several lists or a workflow that a person
    starts without a row. Declare the lists in column order and the add pages
    of records with an add form. Keep each page that the package declares at
    the same path and the navigation that the package gives the app."""
    modules = super(app, app).discover()
    module = sys.modules[f"{app.package}.manifest"]
    declared = app.page_routes.all()
    paths = _pages_by_path(declared)
    claimed = {page.subject.subject_type for page in declared if page.subject}
    records_with_pages = manifest.records_with_pages
    records = {record.name: record for record in manifest.records}

    def declare_page(path: str, name: str, label: str, read: PageFunction) -> PageRoute:
        if path in paths:
            return paths[path]
        read.__module__ = app.package
        read.__name__ = name
        return ui.page(path, label=label)(read)

    async def read_overview() -> ui.Page:
        return await get_home_page(app, manifest)

    def declare_list(record: spec.Record) -> PageRoute:
        name = models.snake_name(record.name)
        title = f"Add {record.get_label().lower()}"

        async def read_list() -> ui.Page:
            return await get_list_page(app, manifest, record)

        async def read_add() -> ui.Page:
            link = get_list_link(app, record)
            return ui.Page(
                title,
                parents=[link],
                controls=[ui.Link("Cancel", page=link.page)],
                blocks=await get_add_blocks(
                    app, module, record, manifest, records, arguments={}, is_add_page=True
                ),
            )

        listing = declare_page(f"/{name}", f"list:{name}", record.get_list_label(), read_list)
        if record.name in manifest.subjects and not record.saves:
            entries = actions.list_add_entries(record, manifest, records)
            if not holds_rows_in_a_row(entries):
                declare_page(f"/{name}/add", f"add:{name}", title, read_add)
        return listing

    def reader(record: spec.Record, name: str, field: spec.Field | None = None):
        async def read_row(row_id: int, edit: str = "") -> ui.Page:
            return await get_record_page(app, manifest, record, row_id, field, edit=edit)

        # A page is named for its function, and Druks finds its app by its module.
        read_row.__name__ = name
        read_row.__module__ = app.package
        return read_row

    navigation = []

    if manifest.has_overview:
        landing = declare_page("/", "app:overview", "Overview", read_overview)
        navigation.append(landing.name)
    for name in manifest.list_names:
        navigation.append(declare_list(records[name]).name)
    if "navigation" not in vars(app):
        app.navigation = navigation

    for record in manifest.records:
        model = getattr(module, record.name)
        if record.name not in records_with_pages or model.subject_type in claimed:
            continue
        name = model.subject_type
        overview = ui.page(f"/{name}/{{row_id}}", label="Overview", subject=model)(
            reader(record, name)
        )
        for field in record.fields:
            if field.many and field.type in records:
                overview.child(f"/{field.name}", label=field.get_label())(
                    reader(record, f"{name}.{field.name}", field)
                )
    return modules


async def get_parents(
    app: type[App], manifest: spec.App, record: spec.Record, row
) -> list[ui.Link]:
    """Follow the row that lists this row in a ``many`` field, then its owner, while
    each has a page. Stop at the first record with a list page. The first link
    opens that list. Each next link opens an owner row, outermost first."""
    if record.name in manifest.list_names:
        return [get_list_link(app, record)]
    module = sys.modules[f"{app.package}.manifest"]
    for owner, column in list_owners(manifest, record):
        if owner.name in manifest.records_with_pages and (owner_id := getattr(row, column)):
            parent = await getattr(module, owner.name).get(id=owner_id)
            parents = await get_parents(app, manifest, owner, parent)
            return [*parents, ui.Link(str(parent), subject=parent)]
    return []


async def get_record_page(
    app: type[App],
    manifest: spec.App,
    record: spec.Record,
    row_id: int,
    list_field: spec.Field | None = None,
    *,
    edit: str = "",
) -> ui.Page:
    """The page of the row ``row_id`` of ``record``, for the caller. A row with a sign-in
    of another person is a row that does not exist. Each tab shows the path and the
    count of each list. When a workflow works on the record, the page follows the
    row and shows its status.

    Overview shows the open question or failure first, then the fields of the row
    and a card for each markdown and each file. A file shows as ``get_file_block``
    says, or as ``FILE_GONE``. The header offers the starts from ``get_start_actions``
    and Edit when the row has editable fields.

    With ``edit="1"``, the form shows the editable fields. The other fields stay on
    the page. The question or failure stays first. Cancel and Save return to Overview.
    Only a record with a workflow has Remove. It appears during the edit, or on
    Overview when the row has no editable fields.

    A tab for ``list_field`` shows the rows that the field lists. When a workflow
    works on the listed record, the section follows those rows and shows the add
    form if the new row can link to its owner."""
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
    parents = await get_parents(app, manifest, record, row)
    counts = {}
    owner_link = f"_{models.snake_name(record.name)}_id"
    for field in record.fields:
        if field.many and field.type in records and field is not list_field:
            table = getattr(module, field.type).__table__
            count = select(func.count()).where(table.c[owner_link] == row.id)
            counts[f"{model.subject_type}.{field.name}"] = count.scalar_subquery()
    tab_counts = {}
    if counts:
        totals = (await db_session().execute(select(*counts.values()))).one()
        tab_counts = dict(zip(counts, totals, strict=True))
    status = ui.SubjectStatus(row) if record.name in subjects else None
    if list_field:
        listed = records[list_field.type]
        table = await get_listed_table(module, record, list_field, records, manifest, row)
        tab_counts[f"{model.subject_type}.{list_field.name}"] = len(table.rows)
        blocks = [table]
        follows = None
        if listed.name in subjects:
            follows = getattr(module, listed.name)
            if link := find_owner_link(listed, record, manifest, records):
                key = next(field.name for field in record.fields if field.key)
                blocks += await get_add_blocks(
                    app,
                    module,
                    listed,
                    manifest,
                    records,
                    arguments={link: read_value(model, key, row)},
                )
        section = ui.Section(name=f"list_{list_field.name}", follows=follows, blocks=blocks)
        return RecordPage(
            str(row), parents=parents, status=status, tab_counts=tab_counts, blocks=[section]
        )

    entries = actions.list_edit_entries(record, records)
    inputs = {entry.name for entry in entries} if edit == "1" else set()
    arguments = {"row_id": str(row.id)}
    controls = []
    links = []
    if not inputs:
        starts, links = await get_start_actions(app, module, record, manifest, records, row)
        if len(starts) > 1:
            controls.append(ui.Menu("Start", starts))
        else:
            controls.extend(starts)
        if entries:
            controls.append(
                ui.Link("Edit", page=model.subject_type, arguments={**arguments, "edit": "1"})
            )
    if status and (inputs or not entries):
        destination = ui.Link(url=f"/{app.name}")
        if manifest.has_overview and record.name in manifest.list_names:
            destination = get_list_link(app, record)
        controls.append(
            ui.Action(
                label=f"Remove {record.get_label().lower()}",
                operation=actions.get_record_operation("remove", record),
                arguments=arguments,
                tone="danger",
                confirm=f"Remove {row}? Druks stops the work on it.",
                link=destination,
            )
        )
    shown = [
        field.name
        for field in record.fields
        if field.type not in ("markdown", "file")
        and not (field.many and field.type in records)
        and not (field.key and record.title_field)
        and field.name not in inputs
    ]
    files = [field.name for field in record.fields if field.type == "file"]
    lookups = await get_lookups(
        module, record, records, records_with_pages, [*shown, *files, *inputs], [row]
    )
    cells = get_cells(model, record, records, records_with_pages, shown, lookups, row)
    fields = {field.name: field for field in record.fields}
    facts = [
        ui.Fact(fields[name].get_label(), cell) for name, cell in zip(shown, cells, strict=True)
    ]
    main = []
    if inputs:
        services = {service.slug: service for service in registry.service_registry.declared()}
        overview = ui.Link("Cancel", page=model.subject_type, arguments=arguments)
        controls.append(overview)
        main.append(
            ui.Form(
                layout="inplace",
                fields=await get_edit_fields(module, entries, records, services, lookups, row),
                action=ui.Action(
                    label="Save",
                    operation=actions.get_record_operation("edit", record),
                    arguments=arguments,
                    tone="primary",
                    link=overview,
                ),
            )
        )
        main.extend(list_sign_in_links(app, entries, services))

    for field in record.fields:
        if field.type not in ("markdown", "file"):
            continue
        value = read_value(model, field.name, row)
        if not value:
            continue
        if field.name in inputs:
            if field.type == "file":
                main.append(
                    ui.Action(
                        label=f"Remove {field.get_label().lower()}",
                        operation=actions.get_record_operation("edit", record),
                        arguments={**arguments, field.name: None},
                        tone="danger",
                        confirm=f"Remove {value.name} from {row}?",
                    )
                )
            continue
        if field.type == "markdown":
            content = ui.Markdown(value)
        elif value.id in lookups[field.name]:
            content = ui.Text(FILE_GONE)
        else:
            content = get_file_block(ui.FileSummary.model_validate(value))
        main.append(ui.Card(title=field.get_label(), blocks=[content]))

    blocks = main
    if facts:
        details = ui.Card(title="Details", blocks=[ui.Facts(facts)])
        if main:
            blocks = [ui.Columns([ui.Stack(main), details], layout="sidebar")]
        else:
            blocks = [details]
    question_rows = []
    if status:
        blocks.insert(0, ui.GateControls(row))
        work = await get_row_work(app, [model.subject_type], row_id=row.id)
        if await db_session().scalar(select(work.c.needs_answer)):
            attention = await list_rows_needing_attention(app, manifest)
            questions = [item.row for item in attention if item.needs_answer]
            # Another person can answer between the two reads.
            if row in questions:
                question_rows = [ui.Link(subject=each) for each in questions]
    return RecordPage(
        str(row),
        parents=parents,
        status=status,
        tab_counts=tab_counts,
        question_rows=question_rows,
        blocks=[ui.Section(name="row", blocks=blocks), *links],
        controls=controls,
    )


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
    return await get_table(module, listed_record, records, manifest, columns, rows, field)


async def get_edit_fields(
    module, entries: list[BodyEntry], records: dict, services: dict, lookups: dict, row
) -> list[ui.Field]:
    """The fields of the edit, one for each value that the edit takes, as
    ``get_form_field`` says. Each starts with the value of the row. A link starts with the key
    of the linked row and a user with the username. The edit gets both from
    ``lookups`` by id. A sign-in starts with the name of the row. An upload
    starts empty. A separate action removes a file that the row holds."""
    model = type(row)
    fields = []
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
    return fields


async def get_start_actions(
    app: type[App], module, record: spec.Record, manifest: spec.App, records: dict, row
) -> tuple[list[ui.Action], list[ui.Link]]:
    """One action for each workflow of ``record`` that starts ``onDemand`` on ``row``.
    Each action shows the label of the workflow or its name in words. Only a
    single workflow with no label gets "Start" before its name.
    Each input has a field, as ``get_form_field`` says. An input named like a
    field takes the value of the row when the form leaves it empty. A form
    cannot hold rows inside a row, so the page omits those starts. Each service
    that the inputs ask for has a link to connect a sign-in."""
    services = {service.slug: service for service in registry.service_registry.declared()}
    field_names = {field.name for field in record.fields}
    choices = []
    for workflow in manifest.workflows:
        if workflow.record == record.name and workflow.runs.on_demand:
            entries = actions.list_start_entries(workflow, records)
            if not holds_rows_in_a_row(entries):
                choices.append((workflow, entries))

    starts = []
    signs_in = {}
    for workflow, entries in choices:
        fields = []
        for entry in entries:
            if entry.name in field_names:
                kept = "Leave it empty to keep the value of this row."
                entry = dataclasses.replace(entry, help=kept)
            if entry.declaration.type in services:
                signs_in[entry.declaration.type] = services[entry.declaration.type]
            fields.append(await get_form_field(module, entry, records, services))
        label = workflow.label or spec.make_label(workflow.name)
        if len(choices) == 1 and not workflow.label:
            label = f"Start {label.lower()}"
        starts.append(
            ui.Action(
                label=label,
                operation=actions.get_start_operation(workflow),
                arguments={"row_id": str(row.id)},
                fields=fields,
                tone="primary",
            )
        )
    links = [
        ui.Link(f"Connect a {service.title} sign-in", url=getattr(app, service.slug).connect_url)
        for service in signs_in.values()
    ]
    return starts, links
