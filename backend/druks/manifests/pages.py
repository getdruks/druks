"""The pages that Druks makes for an App file."""

import dataclasses
import re
import sys
from collections.abc import Iterator, Sequence
from datetime import datetime
from types import ModuleType

import pydantic
import pydantic_core
from sqlalchemy import (
    CTE,
    Select,
    Subquery,
    Text,
    case,
    cast,
    func,
    literal,
    null,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, raiseload, selectinload
from sqlalchemy.sql import ColumnElement

from druks import models, registry, ui
from druks.accounts.models import Account
from druks.apps import App
from druks.db import db_session
from druks.durable.enums import STOPPED_STATES, RunState
from druks.durable.models import AgentCall, Run
from druks.durable.schemas import SubjectStatus
from druks.exceptions import ObjectNotFound
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord
from druks.prompts.resolver import get_template_from_text
from druks.ui.page import PageFunction, PageRoute

from . import actions, constants, python_types, spec
from .datastructures import BodyEntry
from .schemas import RecordPage, RedirectPage, RefreshedPage

# What a cell and the page of a row show for a file that someone deleted.
FILE_GONE = "The file is gone."
WEB_ADDRESS = re.compile(r"https?://\S+")


async def get_home_page(app: type[App], manifest: spec.App) -> ui.Page:
    """The home page of the App file of ``app``. Overview holds the workflows that
    a person starts without a row. Above them it shows questions for the
    caller and the rows whose work failed. With one list and no such workflow,
    the home page opens the only row that the caller sees, or shows the list
    otherwise."""
    records = {record.name: record for record in manifest.records}
    lists = manifest.navigation_record_names

    if not manifest.has_overview:
        if lists:
            return await get_list_page(app, manifest, records[lists[0]], is_home=True)
        return ui.Page(app.title, description=app.description)

    account = await Account.get_caller(db_session())
    questions, failures = await get_overview_rows(app, manifest, account)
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
    sections = [ui.Section(name="attention", blocks=blocks or [ui.Text("Nothing waits for you.")])]

    workflows = manifest.overview_workflows
    if workflows:
        module = sys.modules[f"{app.package}.manifest"]
        cards = await get_workflow_cards(module, workflows, records)
        form_starts = list_form_starts(workflows, records)
        start_entries = [entry for _, entries in form_starts for entry in entries]
        services = {service.slug: service for service in registry.service_registry.declared()}
        links = list_sign_in_links(app, start_entries, services)
        sections.append(ui.Section(name="workflows", title="Workflows", blocks=[*cards, *links]))
    return RefreshedPage(
        "Overview",
        description=app.description,
        blocks=[*await list_strip_blocks(app, account), *sections],
    )


async def list_strip_blocks(app: type[App], account: Account | None) -> list[ui.Metrics]:
    """The strip of numbers on top of Overview and of each list page: one ``ui.Metrics``
    with the ``metrics`` of the App file, or nothing for a file with none. It counts the
    rows that ``account`` sees, each field of the app in the same query. A description
    reads each of them as ``app.<name>``, and it is empty when its template cannot give
    a text."""
    manifest = app.manifest
    if not manifest.metrics:
        return []
    session = db_session()
    module = sys.modules[f"{app.package}.manifest"]
    numbers = []
    for field in manifest.fields:
        model = getattr(module, field.path.partition(".")[0])
        numbers.append(model.select_counted_field(field, account).scalar_subquery())
    values = (await session.execute(select(*numbers))).one()
    counts = {}
    cells = {}
    for field, value in zip(manifest.fields, values, strict=True):
        counts[field.name] = value
        cells[field.name] = get_value_cell(field, value)
    return [await get_metric_strip(manifest, cells, app=counts)]


async def get_metric_strip(
    owner: spec.App | spec.Record, cells: dict[str, ui.Value], **context: dict
) -> ui.Metrics:
    """The strip of the ``metrics`` of ``owner``, the app or a record. ``cells`` gives
    what each number shows, by the name of its field. ``context`` gives what the
    descriptions read: ``app`` or ``record``, with the value of each field by name. A
    description is empty when its template cannot give a text."""
    fields = {field.name: field for field in owner.fields}
    metrics = []
    for entry in owner.metrics:
        field = fields[entry.field]
        try:
            description = await get_template_from_text(entry.description).render_async(**context)
        except constants.TEMPLATE_ERRORS:
            # A number over no rows is empty, and a line that divides by it has no text.
            description = ""
        metrics.append(
            ui.Metric(entry.label or field.get_label(), cells[field.name], description=description)
        )
    return ui.Metrics(metrics)


def select_runs_needing_attention(
    app: type[App],
    subject_types: Sequence[str],
    account: Account | None,
) -> Subquery:
    """The rows that need the caller or have stopped. A question for someone else
    still takes precedence over a failure on the same row."""
    status_runs = Run.get_status_runs([workflow.kind for workflow in app.workflows.all()], account)
    return (
        select(status_runs)
        .where(
            status_runs.c.subject_type.in_(subject_types),
            status_runs.c.needs_answer | status_runs.c.state.in_(STOPPED_STATES),
        )
        .subquery()
    )


def list_owners(manifest: spec.App, record: spec.Record) -> Iterator[tuple[spec.Record, str]]:
    """Each record that can list this row and the column that identifies its owner."""
    for owner in manifest.records:
        if owner.find_list_of(record):
            yield owner, owner.link_column


def get_records_by_model(
    module: ModuleType, manifest: spec.App
) -> dict[type[models.StoredSubject], spec.Record]:
    """The records whose rows have pages, keyed by their table class."""
    names = manifest.records_with_pages
    return {
        getattr(module, record.name): record for record in manifest.records if record.name in names
    }


async def get_statuses_for_subjects(
    app: type[App],
    session: AsyncSession,
    identities: list[tuple[str, str]],
    account: Account | None,
) -> dict[tuple[str, str], SubjectStatus]:
    """Where the work on each ``(subject_type, subject_id)`` stands. A row that shows no
    word of its own, with no work or only a success, takes the state of the first row
    that it lists and that ``account`` sees: a question for the caller, then a failure,
    then work in progress, and the order of the lists inside one of these. Only the rows
    that the row lists itself count, not the rows that these list. Such a status names
    the listed row in ``row``, as a line of activity names another row."""
    statuses = await super(app, app).get_statuses_for_subjects(session, identities, account)
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    records = get_records_by_model(module, manifest)
    lists = []
    for model, record in records.items():
        ids = [
            int(subject_id)
            for (subject_type, subject_id), status in statuses.items()
            if subject_type == model.subject_type
            and (not status.state or status.state == RunState.FINISHED)
        ]
        if not ids:
            continue
        for position, name in enumerate(manifest.get_listed_subjects(record)):
            listed = getattr(module, name)
            owner_link = listed.__table__.c[record.link_column]
            lists.append(
                select(
                    literal(model.subject_type).label("owner_type"),
                    owner_link.label("owner_id"),
                    literal(position).label("position"),
                    literal(listed.subject_type).label("subject_type"),
                    listed.id,
                ).where(owner_link.in_(ids), listed.is_visible_to(account))
            )
    if not lists:
        return statuses

    rows = union_all(*lists).subquery()
    work = Run.get_status_runs([workflow.kind for workflow in app.workflows.all()], account)
    is_stopped = work.c.state.in_(STOPPED_STATES)
    is_working = work.c.state.in_((RunState.SCHEDULED, RunState.RUNNING))
    owner = rows.c.owner_type, rows.c.owner_id
    statement = (
        select(*owner, rows.c.subject_type, rows.c.id)
        .join(
            work,
            (work.c.subject_type == rows.c.subject_type)
            & (work.c.subject_id == cast(rows.c.id, Text)),
        )
        # A question for another person is no state for the caller.
        .where(work.c.needs_answer | is_stopped | is_working)
        .distinct(*owner)
        .order_by(
            *owner,
            case((work.c.needs_answer, 0), (is_stopped, 1), else_=2),
            rows.c.position,
            rows.c.id,
        )
    )
    first_rows = (await session.execute(statement)).all()
    if not first_rows:
        return statuses
    listed_statuses = await super(app, app).get_statuses_for_subjects(
        session, [(each.subject_type, str(each.id)) for each in first_rows], account
    )
    listed_rows = {}
    for model in records:
        ids = [each.id for each in first_rows if each.subject_type == model.subject_type]
        if ids:
            for row in await session.scalars(select(model).where(model.id.in_(ids))):
                listed_rows[model.subject_type, row.id] = row
    for owner_type, owner_id, subject_type, row_id in first_rows:
        row = listed_rows[subject_type, row_id]
        link = ui.Link(row.key, subject=row).model_dump(mode="json", by_alias=True)
        status = listed_statuses[subject_type, str(row_id)]
        statuses[owner_type, str(owner_id)] = status.model_copy(update={"row": link})
    return statuses


async def list_rows_above_and_below(
    app: type[App], session: AsyncSession, row, account: Account | None
) -> list[models.StoredSubject]:
    """The rows with a page that ``account`` sees above ``row`` and below it in the lists
    of the App file: the row that lists it, the row that lists that one, and so on, and
    each row that it lists, at any depth. A row beside it, in the same list, is not one
    of them. The activity of ``row`` also shows the facts of these rows."""
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    pages = get_records_by_model(module, manifest)
    records = {record.name: record for record in manifest.records}
    related = []
    record = pages[type(row)]
    above = row
    while owners := [
        (owner, column) for owner, column in list_owners(manifest, record) if getattr(above, column)
    ]:
        [(record, column), *_] = owners
        above = await session.get(getattr(module, record.name), getattr(above, column))
        related.append(above)
    lists = [(pages[type(row)], [row.id])]
    while lists:
        record, ids = lists.pop()
        for field in record.fields:
            if not (field.many and field.type in records):
                continue
            model = getattr(module, field.type)
            statement = select(model).where(model.__table__.c[record.link_column].in_(ids))
            below = (await session.scalars(statement)).all()
            if below:
                lists.append((records[field.type], [each.id for each in below]))
                related.extend(below)
    return [each for each in related if type(each) in pages and each.is_visible_to(account)]


def has_no_row_page(work: CTE | Subquery, subject_types: Sequence[str]) -> ColumnElement[bool]:
    """The dock and Overview use this rule to count the same questions without a row page."""
    return work.c.subject_id.is_(None) | work.c.subject_type.not_in(subject_types)


async def list_rows_needing_attention(
    app: type[App], manifest: spec.App, account: Account | None
) -> list[tuple[models.StoredSubject, str, bool, datetime, Run]]:
    """The rows that need the caller, longest wait first, and the rows that failed.
    Each title starts with the title of the row that lists it, if one does.
    Only the work that gives a row its status counts. Skip a row whose
    question waits for someone else. Work can outlive a row, so include
    only rows that the caller can still open."""
    session = db_session()
    module = sys.modules[f"{app.package}.manifest"]
    records = get_records_by_model(module, manifest)
    work = select_runs_needing_attention(app, [model.subject_type for model in records], account)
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
    runs = (await session.execute(statement)).all()
    row_ids = {}
    for subject_type, subject_id, *_ in runs:
        row_ids.setdefault(subject_type, []).append(int(subject_id))

    visible_rows = {}
    for model, record in records.items():
        if model.subject_type not in row_ids:
            continue
        statement = select(model).where(
            model.is_visible_to(account),
            model.id.in_(row_ids[model.subject_type]),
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
    for subject_type, subject_id, needs_answer, since, run in runs:
        if visible := visible_rows.get((subject_type, subject_id)):
            row, title = visible
            rows.append((row, title, needs_answer, since, run))
    return rows


async def get_overview_rows(
    app: type[App], manifest: spec.App, account: Account | None
) -> tuple[list[ui.TableRow], list[ui.TableRow]]:
    """The "Needs you" table lists questions for the caller, longest wait first.
    Review opens the row. Each question without a row page links to its run.
    A question with no row has the label of its workflow as its title, so its
    Question cell is empty.
    The "Failed" table shows when work stopped on each row and the reason, if known."""
    questions = []
    failures = []
    session = db_session()
    rows = await list_rows_needing_attention(app, manifest, account)

    for row, title, needs_answer, since, run in rows:
        link = ui.Link(subject=row)
        if needs_answer:
            questions.append((since, run.id, title, run.workflow.get_label(), link))
        else:
            failures.append(
                ui.TableRow(
                    [
                        ui.TextValue(title),
                        ui.TextValue(run.failure_message or ""),
                        ui.TimeValue(since),
                        ui.TextValue("Open", link=link),
                    ]
                )
            )

    module = sys.modules[f"{app.package}.manifest"]
    records = get_records_by_model(module, manifest)
    subject_types = [model.subject_type for model in records]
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
        label = app.workflows.get(kind).get_label()
        link = ui.Link(url=f"/runs/{run_id}")
        if key:
            questions.append((moment, run_id, key, label, link))
        else:
            questions.append((moment, run_id, label, "", link))

    question_rows = [
        ui.TableRow(
            [
                ui.TextValue(title),
                ui.TextValue(question),
                ui.TimeValue(moment),
                ui.TextValue("Review", link=link),
            ]
        )
        for moment, _, title, question, link in sorted(questions)
    ]
    return question_rows, failures


def get_pages_by_path(pages: Sequence[PageRoute]) -> dict[str, PageRoute]:
    return {page.route: page for page in pages}


def get_list_link(app: type[App], record: spec.Record) -> ui.Link:
    """Open the page at the list path, also when the package declares it.
    The list stays open even when the caller sees only one row."""
    path = f"/{models.snake_name(record.name)}"
    page = get_pages_by_path(app.page_routes.all())[path]
    return ui.Link(page.label, page=page.name)


def list_page_count_queries(app: type[App], waiting: CTE, account: Account | None) -> list[Select]:
    """Count distinct visible rows on each page of the app.
    Each question without a row page counts on the home page of the app."""
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    home = f"/{app.name}"
    records = get_records_by_model(module, manifest)
    subject_types = [model.subject_type for model in records]

    def get_list_path(record: spec.Record) -> ColumnElement:
        if record.name in manifest.navigation_record_names:
            link = get_list_link(app, record)
            return literal(link.get_address(app.name, app.page_routes.all()))
        table = getattr(module, record.name).__table__
        paths = []

        for owner, column in list_owners(manifest, record):
            parent = getattr(module, owner.name).__table__
            paths.append(
                select(get_list_path(owner)).where(parent.c.id == table.c[column]).scalar_subquery()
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
        page = func.coalesce(get_list_path(record), home).label("page")
        rows = (
            select(model.id, page)
            .join(waiting, waiting.c.subject_id == cast(model.id, Text))
            .where(
                model.is_visible_to(account),
                waiting.c.app == app.name,
                waiting.c.subject_type == model.subject_type,
            )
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
    opens the row when the caller sees exactly one. The shell reads the list again
    with the dock when it has more rows than it shows, or when a row can show the
    state of a row that it lists."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    session = db_session()
    account = await Account.get_caller(session)
    work = select_runs_needing_attention(app, [model.subject_type], account)
    priority = case((work.c.needs_answer, 0), (work.c.run_id.is_not(None), 1), else_=2)
    statement = model.select_board_rows(account, priority).outerjoin(
        work, work.c.subject_id == cast(model.id, Text)
    )
    # An extra row means the board stream can miss a change to the list.
    rows = list(await session.scalars(statement.limit(models.BOARD_LIMIT + 1)))
    if is_home and len(rows) == 1:
        [row] = rows
        return RedirectPage(row.key, redirect=ui.Link(subject=row))

    controls = []
    pages = get_pages_by_path(app.page_routes.all())

    if add_page := pages.get(f"/{models.snake_name(record.name)}/add"):
        controls.append(ui.Link(add_page.label, page=add_page.name, tone="primary"))
    records = {each.name: each for each in manifest.records}
    subjects = manifest.subjects
    is_refreshed = manifest.get_listed_subjects(record) or len(rows) > models.BOARD_LIMIT
    page = RefreshedPage if is_refreshed else ui.Page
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
        blocks=[*await list_strip_blocks(app, account), section],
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
) -> list[ui.Card]:
    """A card for each of ``workflows``, a workflow with no record that runs
    ``onDemand``. A card has the ``description`` of a Workflow file and a form that
    starts it, with a field for each input, as ``get_form_field`` says. Its button is
    the ``label`` of the workflow. A form cannot give rows inside a row, so the card
    of a workflow whose start takes them says so.
    ``module`` holds the tables of the records of an App file."""
    services = {service.slug: service for service in registry.service_registry.declared()}
    cards = []
    for workflow in workflows:
        blocks = []
        entries = actions.list_start_entries(workflow, records)
        if holds_rows_in_a_row(entries):
            blocks.append(ui.Text("Start it from Chat: a form cannot hold its inputs."))
        else:
            fields = [await get_form_field(module, entry, records, services) for entry in entries]
            blocks.append(
                ui.Form(
                    fields=fields,
                    action=ui.Action(
                        label=workflow.get_start_label(),
                        operation=actions.get_start_operation(workflow),
                    ),
                )
            )
        title = workflow.get_label()
        cards.append(ui.Card(title=title, description=workflow.description or "", blocks=blocks))
    return cards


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
        key = records[declaration.type].key_field.name
        title_column = null()
        if title_field := records[declaration.type].title_field:
            title_column = linked.c[title_field.name]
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


def list_form_starts(
    workflows: list[spec.AppWorkflow], records: dict
) -> list[tuple[spec.AppWorkflow, list[BodyEntry]]]:
    """Each workflow of ``workflows`` whose start a form can hold, with the entries of
    the start."""
    starts = []
    for workflow in workflows:
        entries = actions.list_start_entries(workflow, records)
        if not holds_rows_in_a_row(entries):
            starts.append((workflow, entries))
    return starts


async def get_sign_in_field(service, shared: dict, value: str) -> ui.SelectField:
    """A select of the live sign-ins of the caller to ``service``, on the sign-in named
    ``value``. A body takes the login of a sign-in, so a sign-in with no login is no
    option. ``shared`` holds what each field of the form takes."""
    account = await Account.get_caller(db_session())
    connections = await service.list_for_account(account)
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
    """The columns of the list of ``record``, by name: its ``columns`` in their order,
    or else its title or key, each other field that a list cell can show, in the order
    of the file, and ``status``. A title field replaces the key, and comes first when
    ``columns`` leaves it out.
    A markdown field has no cell, because a list cell holds one line. The field with
    ``status: true`` has none either, because ``status`` shows it. A record with
    no key or title field starts with ``key``, a name that no field takes. The row
    shows itself by its record and its id, and that cell links the row to its page.
    A record outside ``subjects`` has no runs, so it has no ``status``."""
    key = record.key_field
    title = record.title_field
    if record.columns:
        columns = record.columns
        if title:
            columns = [name for name in columns if not (key and name == key.name)]
            if title.name not in columns:
                columns = [title.name, *columns]
        elif not key:
            columns = ["key", *columns]
    else:
        first = title or key
        shown = [
            field.name
            for field in record.fields
            if field is not first
            and not field.key
            and not field.is_status
            and field.type != "markdown"
        ]
        columns = [first.name if first else "key", *shown, "status"]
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
    title = list_field.get_label() if list_field else ""
    detail_names = []
    if list_field:
        title_field = record.title_field
        heading = title_field or record.key_field
        heading_name = heading.name if heading else "key"
        pages = registry.get_app(manifest.name).page_routes.all()
        detail_names = [
            name
            for name, field in fields.items()
            if name not in columns and not (field.key and title_field)
        ]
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
            parts.append(f"## {escape_markdown(cells[heading_name].text)}")
            for name in detail_names:
                field = fields[name]
                cell = cells[name]
                if field.type == "markdown":
                    value = cell.text
                elif cell.value == "text" and cell.link:
                    value = escape_markdown(cell.text)
                    # The path of a page works when the installation has no public address.
                    if address := cell.link.get_address(manifest.name, pages):
                        value = f"[{value}]({address})"
                else:
                    text = cell.to_markdown()
                    value = escape_markdown(text)
                    # An escape inside a bare address becomes a part of the address.
                    if WEB_ADDRESS.fullmatch(text):
                        value = f"[{value}]({text})"
                if value:
                    parts.extend([f"### {escape_markdown(field.get_label())}", value])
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


def escape_markdown(text: str) -> str:
    """Keep plain words literal in a Markdown panel."""
    marks = r"\`*_<>#|~[]"
    return text.translate(str.maketrans({mark: f"\\{mark}" for mark in marks}))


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
    username. A ``file`` field gives the id of each file that is gone. A counted field
    holds no column either: it gives its number for each row, over the rows that the
    caller sees."""
    lookups = {}
    session = db_session()
    model = getattr(module, record.name)
    counted = [field for field in record.fields if field.name in columns and field.is_counted]
    if counted and rows:
        account = await Account.get_caller(session)
        table = model.__table__
        ids = [row.id for row in rows]
        numbers = [model.get_field_value(field, table, account) for field in counted]
        statement = select(table.c.id, *numbers).where(table.c.id.in_(ids))
        counts = (await session.execute(statement)).all()
        for index, field in enumerate(counted, start=1):
            lookups[field.name] = {each.id: each[index] for each in counts}
    for field in record.fields:
        if field.name in columns and field.type == "file":
            ids = [file.id for row in rows if (file := actions.read_value(model, field.name, row))]
            lookups[field.name] = set(
                await session.scalars(
                    select(FileRecord.id).where(
                        FileRecord.id.in_(ids), FileRecord.deleted_at.is_not(None)
                    )
                )
            )
            continue
        if field.name in columns and field.type == "user":
            ids = [actions.read_value(model, field.name, row) for row in rows]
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
            owner_link = linked.c[record.link_column]
            counts = await session.execute(
                select(owner_link, func.count())
                .where(owner_link.in_([row.id for row in rows]))
                .group_by(owner_link)
            )
            lookups[field.name] = dict(counts.all())
            continue
        ids = [actions.read_value(model, field.name, row) for row in rows]
        linked_key = records[field.type].key_field.name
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
    if record.key_field:
        return str(row)
    label = models.snake_name(record.name).replace("_", " ")
    title = record.title_field
    value = title and actions.read_value(type(row), title.name, row)
    return value or f"{label} {row.id}"


def get_row_status(record: spec.Record, row: models.StoredSubject) -> ui.SubjectStatus:
    """The state of ``row``. While no workflow gives it one, it shows the value of the
    ``status`` field of the record."""
    field = record.status_field
    if not field:
        return ui.SubjectStatus(row)
    return ui.SubjectStatus(row, default=actions.read_value(type(row), field.name, row) or "")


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
            cells.append(get_row_status(record, row))
            continue
        if name == "key" or fields[name].key or fields[name].title:
            if record.name in records_with_pages:
                cells.append(ui.TextValue(row.key, link=ui.Link(subject=row)))
            else:
                # A row with no page of its own can have the address of a site as its name.
                title = get_row_title(record, row)
                address = get_web_address(title)
                cells.append(ui.TextValue(title, link=address and ui.Link(url=title)))
            continue
        field = fields[name]
        if field.many and field.type in records:
            cells.append(ui.NumberValue(lookups[name].get(row.id, 0)))
        elif field.type in records:
            cells.append(get_link_cell(lookups[name], actions.read_value(model, name, row)))
        elif field.type == "user":
            cells.append(ui.TextValue(lookups[name].get(actions.read_value(model, name, row), "")))
        elif field.type == "approval":
            values = {
                column: actions.read_value(model, column, row) for column in [name, *field.covers]
            }
            cells.append(get_value_cell(field, record.get_approval(field, values)))
        elif field.type == "file":
            file = actions.read_value(model, name, row)
            if not file:
                cells.append(ui.TextValue(""))
            elif file.id in lookups[name]:
                cells.append(ui.TextValue(FILE_GONE))
            else:
                cells.append(ui.TextValue(file.name, link=ui.Link(url=file.url)))
        elif field.is_counted:
            cells.append(get_value_cell(field, lookups[name][row.id]))
        else:
            cells.append(get_value_cell(field, actions.read_value(model, name, row)))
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


def get_web_address(text: str) -> pydantic.AnyHttpUrl | None:
    """``text`` as an address, when it is one ``http`` or ``https`` address."""
    if not WEB_ADDRESS.fullmatch(text):
        return
    try:
        return pydantic.AnyHttpUrl(text)
    except pydantic.ValidationError:
        # The pattern takes a text with no host, such as "http://[".
        return


def get_value_cell(field: spec.Field, value):
    """The cell of a field that holds its own value. A text that is one web address
    opens that address."""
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
        case "text" | None if get_web_address(value):
            return ui.TextValue(value, link=ui.Link(url=value))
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
    paths = get_pages_by_path(declared)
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

    def make_row_page(
        record: spec.Record,
        name: str,
        field: spec.Field | None = None,
        *,
        is_activity: bool = False,
    ):
        async def read_row(row_id: int) -> ui.Page:
            return await get_record_page(
                app, manifest, record, row_id, field, is_activity=is_activity
            )

        # A page is named for its function, and Druks finds its app by its module.
        read_row.__name__ = name
        read_row.__module__ = app.package
        return read_row

    navigation = []

    if manifest.has_overview:
        overview = declare_page("/", "app:overview", "Overview", read_overview)
        navigation.append(overview.name)
    for name in manifest.navigation_record_names:
        navigation.append(declare_list(records[name]).name)
    if "navigation" not in vars(app):
        app.navigation = navigation

    for record in manifest.records:
        model = getattr(module, record.name)
        if record.name not in records_with_pages or model.subject_type in claimed:
            continue
        name = model.subject_type
        row_page = ui.page(f"/{name}/{{row_id}}", label="Overview", subject=model)(
            make_row_page(record, name)
        )
        for field in record.fields:
            if field.many and field.type in records:
                row_page.child(f"/{field.name}", label=field.get_label())(
                    make_row_page(record, f"{name}.{field.name}", field)
                )
        if manifest.has_activity(record):
            activity_path = "activity"
            if any(child.path == "/activity" for child in row_page.children):
                activity_path = "row-activity"
            row_page.child(f"/{activity_path}", label="Activity")(
                make_row_page(record, f"{name}.{activity_path}", is_activity=True)
            )
    return modules


async def list_parent_links(
    app: type[App], manifest: spec.App, record: spec.Record, row
) -> list[ui.Link]:
    """Follow the row that lists this row in a ``many`` field, then its owner, while
    each has a page. Stop at the first record with a list page. The first link
    opens that list. Each next link opens an owner row, outermost first."""
    if record.name in manifest.navigation_record_names:
        return [get_list_link(app, record)]
    module = sys.modules[f"{app.package}.manifest"]
    for owner, column in list_owners(manifest, record):
        if owner.name in manifest.records_with_pages and (owner_id := getattr(row, column)):
            parent = await getattr(module, owner.name).get(id=owner_id)
            parents = await list_parent_links(app, manifest, owner, parent)
            return [*parents, ui.Link(str(parent), subject=parent)]
    return []


async def get_record_page(
    app: type[App],
    manifest: spec.App,
    record: spec.Record,
    row_id: int,
    list_field: spec.Field | None = None,
    *,
    is_activity: bool = False,
) -> ui.Page:
    """The page of the row ``row_id`` of ``record``, for the caller. A row with a sign-in
    of another person is a row that does not exist. Each tab shows the path and the
    count of each list. When a workflow works on the record, the page follows the
    row and shows its status.

    Overview shows the open question or failure first, then a card for each markdown
    and each file, and the fields of the row in Details at their side. A file shows as
    ``get_file_block`` says, or as ``FILE_GONE``. The header offers the starts from
    ``list_start_actions``, and "Open on" with the site of the ``url`` of the record when
    it gives one web address. A record with ``metrics`` shows their strip above all of it.

    A row with editable fields shows them in one in-place form, which is Details and
    the card of each editable markdown and file. A field that nobody edits is a fact of
    that form, in its place. The shell offers Edit, and shows the question or failure
    first in both states. Only a record with a workflow has Remove. It is a button of
    the form, or of the header when the row has no editable fields.

    A tab for ``list_field`` shows the section of ``get_listed_section``. With
    ``is_activity``, the tab shows the activity of the row. A record with that tab also
    shows the last three lines on Overview, in "What happened" under the question or
    failure, while Druks works on the row or after the work stopped."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    session = db_session()
    account = await Account.get_caller(session)
    row = await session.scalar(
        select(model).where(model.id == row_id, model.is_visible_to(account))
    )
    if not row:
        raise ObjectNotFound(record.get_label(), {"id": row_id})
    records = {each.name: each for each in manifest.records}
    subjects = manifest.subjects
    records_with_pages = manifest.records_with_pages
    parents = await list_parent_links(app, manifest, record, row)
    counts = {}
    for field in record.fields:
        if field.many and field.type in records and field is not list_field:
            table = getattr(module, field.type).__table__
            count = select(func.count()).where(table.c[record.link_column] == row.id)
            counts[f"{model.subject_type}.{field.name}"] = count.scalar_subquery()
    tab_counts = {}
    if counts:
        totals = (await session.execute(select(*counts.values()))).one()
        tab_counts = dict(zip(counts, totals, strict=True))
    status = get_row_status(record, row) if record.name in subjects else None
    is_refreshed_with_dock = bool(manifest.get_listed_subjects(record))
    if is_activity:
        return RecordPage(
            str(row),
            parents=parents,
            status=status,
            tab_counts=tab_counts,
            is_refreshed_with_dock=is_refreshed_with_dock,
            blocks=[ui.Card(blocks=[ui.SubjectActivity(row)])],
        )
    if list_field:
        section = await get_listed_section(app, manifest, record, list_field, row)
        [table, *_] = section.blocks
        tab_counts[f"{model.subject_type}.{list_field.name}"] = len(table.rows)
        return RecordPage(
            str(row),
            parents=parents,
            status=status,
            tab_counts=tab_counts,
            is_refreshed_with_dock=is_refreshed_with_dock,
            blocks=[section],
        )

    entries = actions.list_edit_entries(record, records)
    arguments = {"row_id": str(row.id)}
    services = {service.slug: service for service in registry.service_registry.declared()}
    form_starts = list_form_starts(manifest.list_start_workflows(record), records)
    starts = await list_start_actions(module, record, form_starts, records, services, row)
    start_entries = [entry for _, start_inputs in form_starts for entry in start_inputs]
    links = list_sign_in_links(app, [*start_entries, *entries], services)
    controls = []
    if len(starts) > 1:
        controls.append(ui.Menu("Start", starts))
    else:
        controls.extend(starts)
    removes = []
    if status:
        if manifest.has_overview and record.name in manifest.navigation_record_names:
            destination = get_list_link(app, record)
        else:
            destination = ui.Link(url=f"/{app.name}")
        removes.append(
            ui.Action(
                label=f"Remove {record.get_label().lower()}",
                operation=actions.get_record_operation("remove", record),
                arguments=arguments,
                tone="danger",
                confirm=f"Remove {row}? Druks stops the work on it.",
                link=destination,
            )
        )
    if not entries:
        controls.extend(removes)
    title_field = record.title_field
    edited = [entry.name for entry in entries]
    shown = [
        field.name
        for field in record.fields
        if field.type not in ("markdown", "file")
        and not (field.many and field.type in records)
        and not (field.key and title_field)
        and field.name not in edited
    ]
    files = [field.name for field in record.fields if field.type == "file"]
    metric_names = [entry.field for entry in record.metrics]
    columns = list(dict.fromkeys([*shown, *metric_names]))
    lookups = await get_lookups(
        module, record, records, records_with_pages, [*columns, *files, *edited], [row]
    )
    values = get_cells(model, record, records, records_with_pages, columns, lookups, row)
    cells = dict(zip(columns, values, strict=True))
    fields = await list_edit_fields(module, entries, records, services, lookups, row)
    inputs = dict(zip(edited, fields, strict=True))
    details = []
    cards = []
    for field in record.fields:
        if field.name in inputs:
            details.append(inputs[field.name])
        elif field.name in shown:
            details.append(ui.Fact(field.get_label(), cells[field.name]))
        if field.type not in ("markdown", "file"):
            continue
        value = actions.read_value(model, field.name, row)
        if not value:
            continue
        if field.type == "file" and value.id in lookups[field.name]:
            content = ui.Text(FILE_GONE)
        elif field.name in inputs:
            # The form shows this text or file in a card of its own.
            continue
        elif field.type == "markdown":
            content = ui.Markdown(value)
        else:
            content = get_file_block(ui.FileSummary.model_validate(value))
        cards.append(ui.Card(title=field.get_label(), blocks=[content]))
    main = []
    if inputs:
        main.append(
            ui.Form(
                layout="inplace",
                title="Details",
                fields=details,
                action=ui.Action(
                    label="Save",
                    operation=actions.get_record_operation("edit", record),
                    arguments=arguments,
                    tone="primary",
                ),
                extra_actions=removes,
            )
        )
    main.extend(cards)

    question_links = []
    if status:
        work = Run.get_status_runs(
            [workflow.kind for workflow in app.workflows.all()],
            account,
            identities=[(model.subject_type, str(row.id))],
        )
        current = (await session.execute(select(work.c.needs_answer, work.c.state))).first()
        if current and current.needs_answer:
            attention = await list_rows_needing_attention(app, manifest, account)
            questions = [subject for subject, _, needs_answer, *_ in attention if needs_answer]
            # Another person can answer between the two reads.
            if row in questions:
                question_links = [ui.Link(subject=each) for each in questions]
        is_shown = current and current.state in (
            *STOPPED_STATES,
            RunState.SCHEDULED,
            RunState.RUNNING,
        )
        if is_shown and manifest.has_activity(record):
            main.insert(
                0, ui.Card(title="What happened", blocks=[ui.SubjectActivity(row, limit=3)])
            )
    question = [ui.GateControls(row)] if status else []
    blocks = [*question, *main]
    if details and not inputs:
        side = ui.Card(title="Details", blocks=[ui.Facts(details)])
        if main:
            blocks = [ui.Columns([ui.Stack(blocks), side], layout="sidebar")]
        else:
            blocks = [*question, side]
    strip = []
    if record.metrics or record.url:
        row_values = {}
        for field in record.fields:
            if field.is_counted:
                row_values[field.name] = lookups[field.name][row.id]
            elif field.holds_one_plain_value:
                row_values[field.name] = actions.read_value(model, field.name, row)
    if record.metrics:
        strip.append(await get_metric_strip(record, cells, record=row_values))
    if record.url:
        try:
            text = await get_template_from_text(record.url).render_async(record=row_values)
        except constants.TEMPLATE_ERRORS:
            # A template that cannot give a text gives no link, as it gives no line of a strip.
            text = ""
        if address := get_web_address(text):
            site = address.host.removeprefix("www.")
            controls.append(ui.Link(f"Open on {site}", url=text))
    return RecordPage(
        str(row),
        parents=parents,
        status=status,
        tab_counts=tab_counts,
        is_refreshed_with_dock=is_refreshed_with_dock,
        question_links=question_links,
        blocks=[*strip, ui.Section(name="row", blocks=blocks), *links],
        controls=controls,
    )


async def get_listed_section(
    app: type[App], manifest: spec.App, record: spec.Record, field: spec.Field, row
) -> ui.Section:
    """The section of the tab of the ``many`` field ``field`` of ``row``: first the table
    of the rows that the field lists. When a workflow works on the listed record, the
    section follows those rows and shows the add form if the new row can link to its
    owner."""
    module = sys.modules[f"{app.package}.manifest"]
    records = {each.name: each for each in manifest.records}
    listed = records[field.type]
    blocks = [await get_listed_table(module, record, field, records, manifest, row)]
    follows = None
    if listed.name in manifest.subjects:
        follows = getattr(module, listed.name)
        if link := find_owner_link(listed, record, manifest, records):
            key = actions.read_value(type(row), record.key_field.name, row)
            blocks += await get_add_blocks(
                app, module, listed, manifest, records, arguments={link: key}
            )
    return ui.Section(name=f"list_{field.name}", follows=follows, blocks=blocks)


async def get_listed_table(
    module, record: spec.Record, field: spec.Field, records: dict, manifest: spec.App, row
) -> ui.Table:
    """The table of the rows that the ``many`` field ``field`` of ``row`` lists, by id,
    in the columns of their record. The check refuses a field typed with a record whose
    key is a sign-in, so each listed row is for all."""
    listed_record = records[field.type]
    listed = getattr(module, field.type)
    table = listed.__table__
    statement = select(listed).where(table.c[record.link_column] == row.id).order_by(table.c.id)
    rows = list(await db_session().scalars(statement))
    columns = list_columns(listed_record, manifest.subjects)
    return await get_table(module, listed_record, records, manifest, columns, rows, field)


async def list_edit_fields(
    module, entries: list[BodyEntry], records: dict, services: dict, lookups: dict, row
) -> list[ui.Field]:
    """The fields of the edit, one for each value that the edit takes, as
    ``get_form_field`` says. Each starts with the value of the row. A link starts with the key
    of the linked row and a user with the username. The edit gets both from
    ``lookups`` by id. A sign-in starts with the name of the row. An upload holds
    the file of the row, unless the file is gone. The option of a linked row links to the
    page of that row, when it has one."""
    model = type(row)
    fields = []
    for entry in entries:
        held = actions.read_value(model, entry.name, row)
        value = held
        if entry.declaration.type in services:
            # The column holds the id of the sign-in, and the body takes its name.
            value = row.key
        elif entry.declaration.type in records:
            value = lookups[entry.name][held][0] if held in lookups[entry.name] else ""
        elif entry.declaration.type == "user":
            value = lookups[entry.name].get(held, "")
        elif entry.declaration.type == "file":
            # The body takes the id of a new file, and an edit that leaves it out keeps
            # the file.
            value = None
        starting = dataclasses.replace(entry, default=pydantic_core.to_jsonable_python(value))
        field = await get_form_field(module, starting, records, services)
        if entry.declaration.type == "file" and held and held.id not in lookups[entry.name]:
            field.value = ui.FileSummary.model_validate(held)
        elif entry.declaration.type in records and held in lookups[entry.name]:
            for option in field.options:
                if option.value == value:
                    option.link = get_link_cell(lookups[entry.name], held).link
        fields.append(field)
    return fields


async def list_start_actions(
    module,
    record: spec.Record,
    form_starts: list[tuple[spec.AppWorkflow, list[BodyEntry]]],
    records: dict,
    services: dict,
    row,
) -> list[ui.Action]:
    """One action for each workflow of ``form_starts``, which ``list_form_starts``
    gives for ``record``, to start it on ``row``.
    Each action shows the label of the workflow or its name in words. Only a
    single workflow with no label gets "Start" before its name.
    Each input has a field, as ``get_form_field`` says. An input named like a
    field takes the value of the row when the form leaves it empty. ``services`` gives
    each declared service by its slug."""
    field_names = {field.name for field in record.fields}
    starts = []
    for workflow, entries in form_starts:
        fields = []
        for entry in entries:
            if entry.name in field_names:
                kept = "Leave it empty to keep the value of this row."
                entry = dataclasses.replace(entry, help=kept)
            fields.append(await get_form_field(module, entry, records, services))
        label = workflow.get_label()
        if len(form_starts) == 1:
            label = workflow.get_start_label()
        starts.append(
            ui.Action(
                label=label,
                operation=actions.get_start_operation(workflow),
                arguments={"row_id": str(row.id)},
                fields=fields,
                tone="primary",
            )
        )
    return starts
