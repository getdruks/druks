"""The pages that Druks makes for an App file."""

import dataclasses
import re
import sys
from calendar import monthrange
from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta
from types import ModuleType
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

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
from sqlalchemy.orm import aliased, load_only, raiseload
from sqlalchemy.sql import ColumnElement

from druks import models, registry, ui
from druks.accounts.models import Account
from druks.apps import App
from druks.db import db_session
from druks.durable.enums import STOPPED_STATES, RunState
from druks.durable.models import Run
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

Month = Annotated[date, pydantic.BeforeValidator(lambda value: date.fromisoformat(f"{value}-01"))]


async def get_home_page(app: type[App], manifest: spec.App) -> ui.Page:
    """The home page of the App file of ``app``. Overview holds the workflows that
    a person starts without a row. Above them it shows questions for the
    caller, the rows whose work failed, and the rows that come next in each list
    with a calendar. With one entry and no such workflow,
    the home page shows that view or list. A record list opens the only row when
    the caller sees exactly one."""
    records = {record.name: record for record in manifest.records}
    lists = manifest.navigation_record_names

    if not manifest.has_overview:
        if lists:
            return await get_list_page(app, manifest, records[lists[0]], is_home=True)
        for view in manifest.views:
            if view.name in manifest.navigation:
                return await get_list_page(app, manifest, records[view.table.rows], view=view)
        return ui.Page(app.title, description=app.description)

    account = await Account.get_caller(db_session())
    questions, failures = await get_overview_rows(app, manifest, account)
    blocks = []
    for title, detail, rows in (
        ("Needs you", "Question", questions),
        ("Failed", "State", failures),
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
    sections.extend(await list_next_sections(app, manifest, account))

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
    """The strip of numbers on Overview, record lists and app views: one ``ui.Metrics``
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
        description = await get_description(entry.description, **context)
        metrics.append(
            ui.Metric(entry.label or field.get_label(), cells[field.name], description=description)
        )
    return ui.Metrics(metrics)


async def get_description(template: str, **context: dict) -> str:
    """The small line that ``template`` gives under a value, from the fields in
    ``context``. A template that fails gives no line."""
    try:
        return await get_template_from_text(template).render_async(**context)
    except constants.TEMPLATE_ERRORS:
        # A number over no rows is empty, and a line that divides by it has no text.
        return ""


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
) -> list[tuple[models.StoredSubject, bool, datetime, Run]]:
    """The rows that need the caller, longest wait first, and the rows that failed.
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
        .options(raiseload("*"), load_only(Run.kind, Run.state))
        .order_by(since, work.c.run_id)
    )
    runs = (await session.execute(statement)).all()
    row_ids = {}
    for subject_type, subject_id, *_ in runs:
        row_ids.setdefault(subject_type, []).append(int(subject_id))

    visible_rows = {}
    for model in records:
        if model.subject_type not in row_ids:
            continue
        statement = select(model).where(
            model.is_visible_to(account),
            model.id.in_(row_ids[model.subject_type]),
        )
        for row in await session.scalars(statement):
            visible_rows[model.subject_type, str(row.id)] = row

    rows = []
    for subject_type, subject_id, needs_answer, since, run in runs:
        if row := visible_rows.get((subject_type, subject_id)):
            rows.append((row, needs_answer, since, run))
    return rows


async def get_overview_rows(
    app: type[App], manifest: spec.App, account: Account | None
) -> tuple[list[ui.TableRow], list[ui.TableRow]]:
    """The "Needs you" table lists questions for the caller, longest wait first.
    Review opens the row. Each question without a row page links to its run.
    A question with no row has the label of its workflow as its title, so its
    Question cell is empty.
    The "Failed" table shows the state of each row and when its work stopped. Both
    tables show a row as its list shows it, and a failed row has the text of its
    failure as its small line."""
    questions = []
    failures = []
    session = db_session()
    attention = await list_rows_needing_attention(app, manifest, account)
    rows_by_model = {}
    for row, *_ in attention:
        rows_by_model.setdefault(type(row), []).append(row)
    cells = {}
    for model, rows in rows_by_model.items():
        cells[model] = await get_list_row_cells(app, model, rows, account)

    for row, needs_answer, since, run in attention:
        link = ui.Link(subject=row)
        cell = cells[type(row)][row.id]
        if needs_answer:
            questions.append((since, run.id, cell, run.workflow.get_label(), link))
        else:
            failures.append(
                ui.TableRow(
                    [
                        cell,
                        get_row_status(row.record, row),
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
            questions.append((moment, run_id, ui.TextValue(key), label, link))
        else:
            questions.append((moment, run_id, ui.TextValue(label), "", link))

    question_rows = [
        ui.TableRow(
            [
                title,
                ui.TextValue(question),
                ui.TimeValue(moment),
                ui.TextValue("Review", link=link),
            ]
        )
        for moment, _, title, question, link in sorted(questions)
    ]
    return question_rows, failures


async def list_next_sections(
    app: type[App], manifest: spec.App, account: Account | None
) -> list[ui.Section]:
    """What comes next in each list of the column that has a calendar: one section for
    each such record with a time from now, in the order of the column. Its table shows
    the next five times, soonest first, each with its row as the list shows it: the
    hour under its day, the row, and the state of a row that a workflow works on. A row
    with two times from now is there two times. The title is the label of the time
    field and "next", and "Calendar" in the head opens the calendar of the list."""
    session = db_session()
    module = sys.modules[f"{app.package}.manifest"]
    sections = []
    for record_name in manifest.navigation_record_names:
        model = getattr(module, record_name)
        record = model.record
        calendar = next((view.calendar for view in record.views if view.calendar), None)
        if not calendar:
            continue
        name = models.snake_name(record.name)
        now = datetime.now(ZoneInfo(model.get_local_timezone(account)))
        work = select_runs_needing_attention(app, [name], account)
        statement = model.select_calendar_rows(account, work, now, None, calendar).limit(5)
        entries = (await session.execute(statement)).all()
        if not entries:
            continue
        rows = {row.id: row for row, *_ in entries}
        cells = await get_list_row_cells(app, model, list(rows.values()), account)
        first, dot, last = calendar.time.partition(".")
        field = record.fields_by_name[first]
        if dot:
            field = model.records[field.type].fields_by_name[last]
        columns = [ui.TableColumn("Time"), ui.TableColumn(record.get_label())]
        has_state = record.name in manifest.subjects
        if has_state:
            columns.append(ui.TableColumn("State", align="end"))
        table_rows = []
        for row, moment, _ in entries:
            day = moment.astimezone(now.tzinfo).date()
            hour = get_cell_text(ui.TimeValue(moment), now.tzinfo, day)
            values = [ui.TextValue(hour), cells[row.id]]
            if has_state:
                values.append(get_row_status(record, row))
            table_rows.append(ui.TableRow(values, group=get_day_group(day, now.date())))
        link = get_list_link(app, record)
        sections.append(
            ui.Section(
                name=f"next_{name}",
                title=f"{field.get_label()} next",
                controls=[ui.Link("Calendar", page=link.page, arguments={"view": "calendar"})],
                blocks=[ui.Table(columns=columns, rows=table_rows)],
            )
        )
    return sections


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
    app: type[App],
    manifest: spec.App,
    record: spec.Record,
    *,
    view: spec.AppView | None = None,
    kind: str = "",
    month: date | None = None,
    is_home: bool = False,
) -> ui.Page:
    """The list of ``record``, or a ``view`` of the app over its rows. The list opens
    the first of the ``views`` of the record unless ``kind`` names another, and a switch
    selects the view when the record has more than one. The calendar shows the visible
    rows in the weeks of ``month``, by default the month of today for the caller. A
    chart shows up to 100 points in category order, one for each visible row with
    all its numbers. A pie needs positive numbers. A timeline shows the last 100
    visible rows with a time, oldest first. The table shows at most 100 rows that
    the caller sees and sets the groups and the order inside each group.
    A view of the app gives its own title and description and has
    no add control. Its grouped table has a heading that names the field.
    A table of a record that a workflow works on follows its rows
    and can have an add form. The ``columns`` of the record give the columns, as
    ``list_columns`` says, and ``get_cells`` gives the cells of a row.

    The page of a row shows the rows that it lists. The list page includes those
    rows too. The record list links to the add page if it exists. Only the home page
    opens the row when the caller sees exactly one. The shell reads the list again
    with the dock for a calendar, a chart, a timeline, a long table or a row that can
    show the state of a row that it lists."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    session = db_session()
    account = await Account.get_caller(session)
    name = models.snake_name(record.name)
    if is_home:
        # A view can leave out rows that have no number or time.
        visible = select(model).where(model.is_visible_to(account)).limit(2)
        rows = list(await session.scalars(visible))
        if len(rows) == 1:
            [row] = rows
            return RedirectPage(row.key, redirect=ui.Link(subject=row))

    section, filters, is_refreshed = await get_list_section(
        app, model, account, view=view, kind=kind, month=month
    )
    if is_refreshed or manifest.get_listed_subjects(record):
        page = RefreshedPage
    else:
        page = ui.Page
    controls = []
    if view:
        title = view.label
        description = view.description
    else:
        title = record.get_list_label()
        description = record.description or ""
        pages = get_pages_by_path(app.page_routes.all())
        if add_page := pages.get(f"/{name}/add"):
            controls.append(ui.Link(add_page.label, page=add_page.name, tone="primary"))
    return page(
        title,
        description=description,
        controls=controls,
        filters=filters,
        blocks=[*await list_strip_blocks(app, account), section],
    )


async def get_list_section(
    app: type[App],
    model,
    account: Account | None,
    *,
    kind: str,
    month: date | None,
    view: spec.AppView | None = None,
    owner: models.StoredSubject | None = None,
) -> tuple[ui.Section, list[ui.RadioField], bool]:
    """The selected view of a list, its switch and whether the view needs a refresh
    with the dock. A record can show a table, calendar, chart or timeline. A view of
    the app has its own table. A tab shows only the visible rows that ``owner`` lists.
    It keeps the row detail in the table and the add form below the view when a new
    row can link to its owner."""
    manifest = app.manifest
    record = model.record
    name = models.snake_name(record.name)
    fields = record.fields_by_name
    list_field = owner and owner.record.find_list_of(record)
    filters = []
    table = view.table if view else record.table
    calendar = None
    chart = None
    timeline = None

    if record.views and not view:
        views = {entry.kind: entry for entry in record.views}
        shown = views.get(kind, record.views[0])
        calendar = shown.calendar
        chart = shown.chart
        timeline = shown.timeline
        if len(views) > 1:
            labels = {
                "table": "List",
                "calendar": "Calendar",
                "chart": "Chart",
                "timeline": "Timeline",
            }
            # The first view opens with no value in the address.
            values = {each: each for each in views} | {record.views[0].kind: ""}
            options = [ui.Option(labels[each], value=values[each]) for each in views]
            filters.append(
                ui.RadioField(name="view", label="View", options=options, value=values[shown.kind])
            )

    if calendar:
        month = month or datetime.now(ZoneInfo(model.get_local_timezone(account))).date()
        block = await get_calendar(app, model, calendar, month, account, owner)
        is_refreshed = True
    elif chart:
        block = await get_chart(model, chart, account, owner)
        is_refreshed = True
    elif timeline:
        block = await get_timeline(app, model, timeline, account, owner)
        is_refreshed = True
    else:
        work = select_runs_needing_attention(app, [name], account)
        statement = model.select_list_rows(account, work, table, owner)
        is_refreshed = False
        if not owner:
            # A tab shows each row that its owner lists. A list shows the first rows,
            # and an extra row means the board stream can miss a change to the list.
            statement = statement.limit(models.BOARD_LIMIT + 1)
        rows = list(await db_session().scalars(statement))
        if not owner:
            is_refreshed = len(rows) > models.BOARD_LIMIT
            rows = rows[: models.BOARD_LIMIT]
        block = await get_table(model, manifest, rows, account, table, list_field)

    blocks = [block]
    follows = model if record.name in manifest.subjects else None
    heading = ""
    if view and (group_field := fields.get(view.table.group)):
        heading = f"By {group_field.get_label().lower()}"
    if list_field:
        name = f"list_{list_field.name}"
        if follows and (link := find_owner_link(record, owner.record, manifest, model.records)):
            module = sys.modules[model.__module__]
            key = actions.read_value(type(owner), owner.record.key_field.name, owner)
            blocks += await get_add_blocks(
                app, module, record, manifest, model.records, arguments={link: key}
            )
    section = ui.Section(name=name, title=heading, follows=follows, blocks=blocks)
    return section, filters, is_refreshed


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
    On the page of an owner row the form goes under the selected view."""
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
        columns = [column.field for column in record.columns]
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
    model,
    manifest: spec.App,
    rows: list,
    account: Account | None,
    table: spec.Table,
    list_field: spec.Field | None = None,
) -> ui.Table:
    """A table of ``rows``, rows of the record of ``model``, in the columns that
    ``list_columns`` gives. An entry of ``columns`` can give a column its label and the
    small line under its value. A path through a list shows the values of the listed
    rows as words. The record list shows the rows that a row lists as chips, and the
    picture of the ``image`` field before the title. A record list and a view of the
    app read where the work on their rows stands one time, for the groups and for the
    small lines: a row whose own work failed shows the text of the failure under its
    title, in place of its small line. ``table`` gives each row its
    group: the value of a field with choices, the day of a time in the timezone of
    ``account``, the cell of the row that a link names, or the state of the row, in the
    order of ``get_status_groups``. Under its day, a time shows the hour only.

    On the page of an owner, ``list_field`` names the table and each row shows the fields
    outside the columns in its detail. A row with a title field omits the key field from
    the detail. Such a table keeps the groups but has no small lines or pictures."""
    record = model.record
    fields = record.fields_by_name
    columns = list_columns(record, manifest.subjects)
    titles = {"status": "Status", "key": record.get_label()}
    titles.update({name: field.get_label() for name, field in fields.items()})
    descriptions = {}
    paths = {}
    for entry in record.columns:
        name, dot, last = entry.field.partition(".")
        if dot:
            listed = model.records[fields[name].type]
            paths[entry.field] = listed.fields_by_name[last]
            titles[entry.field] = paths[entry.field].get_label()
        if entry.label:
            titles[entry.field] = entry.label
        if entry.description and not list_field and entry.field in columns:
            descriptions[entry.field] = entry.description

    group_field = fields.get(table.group)
    zone = ZoneInfo(model.get_local_timezone(account))
    today = datetime.now(zone).date()
    statuses = {}
    if record.name in manifest.subjects and (table.group == "status" or not list_field):
        app = registry.get_app(manifest.name)
        identities = [(model.subject_type, str(row.id)) for row in rows]
        statuses = await app.get_statuses_for_subjects(db_session(), identities, account)
    if table.group == "status":
        states = get_status_groups(model, rows, statuses)
        rows_by_id = {row.id: row for row in rows}
        rows = [rows_by_id[row_id] for row_id in states]
    title = list_field.get_label() if list_field else ""
    heading = record.title_field or record.key_field
    heading_name = heading.name if heading else "key"
    image_field = record.image_field
    detail_names = []
    if list_field:
        image_field = None
        pages = registry.get_app(manifest.name).page_routes.all()
        detail_names = [
            name
            for name, field in fields.items()
            if name not in columns and not (field.key and record.title_field)
        ]
    names = [*columns, *detail_names]
    cell_names = list(names)
    if group_field and group_field.name not in names:
        cell_names.append(group_field.name)
    reads = list(cell_names)
    if descriptions:
        reads.extend(field.name for field in record.fields if field.is_counted)
    if image_field:
        reads.append(image_field.name)
    lookups = await get_lookups(model, reads, rows, account, is_record_list=not list_field)
    has_list_title = not list_field and heading_name in columns
    if has_list_title:
        cell_names.remove(heading_name)
        template = descriptions.pop(heading_name, "")
    table_rows = []
    for row in rows:
        group = ""
        day = None
        cells = get_cells(model, cell_names, lookups, row, is_record_list=not list_field)
        if has_list_title:
            status = None
            if statuses:
                status = statuses[model.subject_type, str(row.id)]
            cells[heading_name] = await get_list_row_cell(row, lookups, template, status)
        if table.group == "status":
            group = states[row.id] or "No value for Status"
        elif group_field and group_field.type in model.records:
            # A linked row that the caller does not see gives an empty cell, and only a
            # row with a page gives a link.
            cell = cells[group_field.name]
            group = cell if cell.link else cell.text
        elif group_field:
            value = actions.read_value(model, group_field.name, row)
            if value and group_field.choices:
                group = value
            elif value:
                day = value.astimezone(zone).date()
                group = get_day_group(day, today)
        if group_field and not group:
            group = f"No value for {group_field.get_label()}"

        for name, field in paths.items():
            words = [
                get_cell_text(get_value_cell(field, value), zone, day)
                for value in lookups[name].get(row.id, [])
            ]
            if len(words) > 1:
                text = f"{', '.join(words[:-1])} and {words[-1]}"
            else:
                text = "".join(words)
            cells[name] = ui.TextValue(text)
        context = get_record_values(row, lookups) if descriptions else {}
        for name in columns:
            cell = cells[name]
            description = ""
            if name in descriptions:
                description = await get_description(descriptions[name], record=context)
            # Only a text shows an hour alone, and only a text has a line under it.
            if type(cell) is ui.TimeValue and day:
                cell = ui.TextValue(get_cell_text(cell, zone, day))
            if description:
                if type(cell) is not ui.TextValue:
                    cell = ui.TextValue(get_cell_text(cell, zone, day))
                cell = cell.model_copy(update={"description": description})
            cells[name] = cell
        key = ""
        parts = []
        if list_field:
            key = str(row.id)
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
        table_rows.append(ui.TableRow(values, group=group, key=key, detail="\n\n".join(parts)))
    label = record.get_label()
    return ui.Table(
        title=title,
        columns=[ui.TableColumn(titles[name]) for name in columns],
        rows=table_rows,
        empty=ui.EmptyState(f"No {title or label} yet."),
    )


async def get_timeline(
    app: type[App],
    model,
    timeline: spec.Timeline,
    account: Account | None,
    owner: models.StoredSubject | None = None,
) -> ui.Timeline:
    """The rows of ``model`` that ``account`` sees and that have the time of
    ``timeline``, oldest first. Each entry is the title of its row in full, its small
    line and its time, and the title opens the page of the row when it has one. A tab
    shows each row that ``owner`` lists, and a list its last 100 rows."""
    visible = model.select_visible_rows(account, owner)
    moment = visible.c[timeline.time]
    statement = select(aliased(model, visible), moment).where(moment.is_not(None))
    if not owner:
        newest = [moment.desc(), visible.c.id.desc()]
        statement = statement.order_by(*newest).limit(models.BOARD_LIMIT)
    entries = (await db_session().execute(statement)).all()
    cells = await get_list_row_cells(app, model, [row for row, _ in entries], account)
    items = []
    # Two rows with the same time keep the order of their ids.
    for row, when in sorted(entries, key=lambda entry: (entry[1], entry[0].id)):
        cell = cells[row.id]
        items.append(
            ui.TimelineItem(
                when=when, title=cell.text, description=cell.description, link=cell.link
            )
        )
    return ui.Timeline(items)


async def get_chart(
    model, chart: spec.Chart, account: Account | None, owner: models.StoredSubject | None = None
) -> ui.Chart:
    """The chart of the rows of ``model`` that ``account`` sees, or of the ones that
    ``owner`` lists: one point for each row, in the order of the category. With more than
    100 rows it shows the last 100, so a chart over time keeps the newest. A time is a
    category as its day and hour for ``account``. A row with no number for a series
    gives no point, and a pie takes only a row with a number above zero."""
    fields = model.record.fields_by_name
    visible = model.select_visible_rows(account, owner)
    category = fields[chart.categories]
    category_value = model.get_field_value(category, visible, account)
    series_fields = [fields[name] for name in chart.series]
    numbers = [model.get_field_value(field, visible, account) for field in series_fields]
    statement = (
        select(category_value, *numbers)
        .select_from(visible)
        .order_by(category_value.desc().nulls_first(), visible.c.id.desc())
        .limit(models.BOARD_LIMIT)
    )
    if chart.kind == "pie":
        statement = statement.where(numbers[0] > 0)
    else:
        statement = statement.where(*(number.is_not(None) for number in numbers))
    rows = (await db_session().execute(statement)).all()[::-1]
    zone = ZoneInfo(model.get_local_timezone(account))
    categories = []
    for value, *_ in rows:
        if value and category.type == "time":
            value = get_cell_text(ui.TimeValue(value), zone, day=None)
        # Zero is a category.
        # ast-grep-ignore: rule-2
        if value is None:
            value = ""
        categories.append(str(value))
    series = []
    for index, field in enumerate(series_fields, start=1):
        points = [row[index] for row in rows]
        series.append(ui.ChartSeries(label=field.get_label(), points=points))
    return ui.Chart(
        kind=chart.kind,
        categories=categories,
        category_label=category.get_label(),
        series=series,
    )


async def get_calendar(
    app: type[App],
    model,
    calendar: spec.Calendar,
    month: date,
    account: Account | None,
    owner: models.StoredSubject | None = None,
) -> ui.Calendar:
    """The weeks of ``month`` with one entry for each row of ``model`` that ``account``
    sees and each time that ``calendar`` gives it. A tab shows only the rows that
    ``owner`` lists. The title of an entry opens the page of the row
    when it has one. An entry of a row that waits for the caller says "Needs you",
    and one of a failed row says "Failed"."""
    session = db_session()
    name = models.snake_name(model.record.name)
    work = select_runs_needing_attention(app, [name], account)
    zone = ZoneInfo(model.get_local_timezone(account))
    # The block shows whole weeks from Monday, with the days around the month.
    first = month.replace(day=1)
    last = month.replace(day=monthrange(month.year, month.month)[1])
    days = [first - timedelta(days=first.weekday()), last + timedelta(days=7 - last.weekday())]
    start, end = (datetime(day.year, day.month, day.day, tzinfo=zone) for day in days)
    statement = model.select_calendar_rows(account, work, start, end, calendar, owner)
    entries = (await session.execute(statement)).all()
    identities = {(name, str(row.id)) for row, _, _ in entries}
    statuses = await app.get_statuses_for_subjects(session, list(identities), account)
    items = []
    for row, when, is_waiting_for_caller in entries:
        status = statuses[name, str(row.id)]
        word = None
        # The state of a listed row is of a question for the caller. A question on the
        # row itself can be for another person.
        if status.gate and (is_waiting_for_caller or status.row):
            word = ui.StatusValue("Needs you", tone="warning")
        elif status.state in STOPPED_STATES:
            word = ui.StatusValue("Failed", tone="danger")
        cell = get_row_cell(row)
        items.append(ui.TimelineItem(when=when, title=cell.text, link=cell.link, status=word))
    return ui.Calendar(month, items)


def get_status_groups(
    model, rows: list, statuses: dict[tuple[str, str], SubjectStatus]
) -> dict[int, str]:
    """The word that each row of ``rows`` shows from ``statuses``, by the id of the row, in
    the order of the groups of ``group: status``: "Needs you", "Failed", the word for
    work in progress, then the words of the ``status`` field in the order of its
    choices, then its other words in their order, and the rows with no word last. A row
    with no state of its own is in the group of the state that it takes from a row that
    it lists. The rows of one group keep the order of ``rows``."""
    words = {}
    for row in rows:
        # The head of a group is the word alone, with no name of a listed row.
        identity = model.subject_type, str(row.id)
        status = statuses[identity].model_dump(mode="json", exclude={"row"})
        value = get_row_status(model.record, row).model_copy(update={"status": status})
        words[row.id] = value.to_markdown()
    heads = ["Needs you", "Failed", "Working"]
    field = model.record.status_field
    if field:
        heads.extend(field.choices)
    order = {}
    for row_id, word in words.items():
        if word in heads:
            order[row_id] = (heads.index(word), "")
        else:
            order[row_id] = (len(heads) + (not word), word)
    return {row_id: words[row_id] for row_id in sorted(words, key=order.get)}


def get_day_group(day: date, today: date) -> str:
    """The local day above a group of rows on a list or on Overview."""
    prefixes = {-1: "Yesterday · ", 0: "Today · ", 1: "Tomorrow · "}
    return prefixes.get((day - today).days, "") + day.strftime("%a %-d %b")


def get_cell_text(cell: ui.Value, zone: ZoneInfo, day: date | None) -> str:
    """The words of ``cell``, for a place that shows a text: a value of a path through a
    list, a chart category, a value with a small line under it, and a time under its
    day. A time on ``day`` is its hour in ``zone``, and another time has its day before
    the hour."""
    if type(cell) is not ui.TimeValue:
        return cell.to_markdown()
    local = cell.when.astimezone(zone)
    if local.date() == day:
        return local.strftime("%H:%M")
    return local.strftime("%a %-d %b, %H:%M")


def get_record_values(row, lookups: dict) -> dict:
    """The fields of ``row`` that a template reads as ``record.<name>``: each field
    with one plain value, and each counted field with its number from ``lookups``."""
    values = {}
    for field in row.record.fields:
        if field.is_counted:
            values[field.name] = lookups[field.name][row.id]
        elif field.holds_one_plain_value:
            values[field.name] = actions.read_value(type(row), field.name, row)
    return values


def escape_markdown(text: str) -> str:
    """Keep plain words literal in a Markdown panel."""
    marks = r"\`*_<>#|~[]"
    return text.translate(str.maketrans({mark: f"\\{mark}" for mark in marks}))


async def get_counts(
    model, fields: list[spec.Field], ids: list[int], account: Account | None
) -> dict:
    """The number of each counted field of ``fields`` for each row of ``ids``, over the
    rows that ``account`` sees, by the name of the field and the id of the row. One
    statement reads them all."""
    counts = {}
    if fields and ids:
        table = model.__table__
        numbers = [model.get_field_value(field, table, account) for field in fields]
        statement = select(table.c.id, *numbers).where(table.c.id.in_(ids))
        rows = (await db_session().execute(statement)).all()
        for index, field in enumerate(fields, start=1):
            counts[field.name] = {row.id: row[index] for row in rows}
    return counts


async def get_lookups(
    model, columns: list[str], rows: list, account: Account | None, *, is_record_list: bool = False
) -> dict:
    """For each column of ``rows`` that is typed with a record, with ``user`` or with
    ``file``, what each of its cells shows, by the id of a row, of an account or of a
    file. A link holds the id of the linked row. It gives the key of that row, which an
    edit needs, and the cell that names it. Outside the record list, that cell has the
    small line of the linked row under it. A ``many`` field holds no column. In the
    record list it gives the rows that name the row in the column ``_<record>_id`` and
    that ``account`` sees, which the list shows as chips. Elsewhere it gives their
    number. A path through a ``many`` field gives the different values of its last field,
    in their order. A ``user`` field holds the id of an account, so its cells show the
    username. A ``file`` field gives the id of each file that is gone. A counted field
    holds no column either: it gives its number for each row, over the rows that the
    caller sees."""
    session = db_session()
    module = sys.modules[model.__module__]
    record = model.record
    ids = [row.id for row in rows]
    counted = [field for field in record.fields if field.name in columns and field.is_counted]
    lookups = await get_counts(model, counted, ids, account)
    fields = record.fields_by_name
    for name in dict.fromkeys(columns):
        first, dot, last = name.partition(".")
        if first in ("key", "status"):
            continue
        field = fields[first]
        if field.type == "file":
            files = [file.id for row in rows if (file := actions.read_value(model, name, row))]
            lookups[name] = set(
                await session.scalars(
                    select(FileRecord.id).where(
                        FileRecord.id.in_(files), FileRecord.deleted_at.is_not(None)
                    )
                )
            )
            continue
        if field.type == "user":
            users = [actions.read_value(model, name, row) for row in rows]
            usernames = await session.execute(
                select(Account.id, Account.username).where(Account.id.in_(users))
            )
            lookups[name] = dict(usernames.all())
            continue
        if field.type not in model.records:
            continue
        listed = getattr(module, field.type)
        linked = listed.select_visible_rows(account)
        if field.many:
            owner = linked.c[record.link_column]
            if dot:
                end = listed.record.fields_by_name[last]
                value = listed.get_field_value(end, linked, account)
                statement = (
                    select(owner, value)
                    .where(owner.in_(ids), value.is_not(None))
                    .distinct()
                    .order_by(owner, value)
                )
            elif is_record_list:
                statement = (
                    select(owner, aliased(listed, linked))
                    .where(owner.in_(ids))
                    .order_by(owner, linked.c.id)
                )
            else:
                counts = await session.execute(
                    select(owner, func.count()).where(owner.in_(ids)).group_by(owner)
                )
                lookups[name] = dict(counts.all())
                continue
            by_owner = {}
            for owner_id, item in await session.execute(statement):
                by_owner.setdefault(owner_id, []).append(item)
            lookups[name] = by_owner
            continue

        linked_ids = [row_id for row in rows if (row_id := actions.read_value(model, name, row))]
        linked_rows = list(
            await session.scalars(
                select(aliased(listed, linked)).where(linked.c.id.in_(linked_ids))
            )
        )
        links = {}
        template = ""
        # Only Details shows the small line of a row under a link to it.
        if not is_record_list and issubclass(listed, models.StoredSubject):
            template = listed.record.title_description
        if template:
            counted = [each for each in listed.record.fields if each.is_counted]
            numbers = await get_counts(listed, counted, [item.id for item in linked_rows], account)
        for item in linked_rows:
            key = actions.read_value(listed, listed.record.key_field.name, item)
            cell = get_row_cell(item)
            if template:
                cell.description = await get_description(
                    template, record=get_record_values(item, numbers)
                )
            links[item.id] = (str(key), cell)
        lookups[name] = links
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


async def get_list_row_cells(
    app: type[App], model, rows: list, account: Account | None
) -> dict[int, ui.TextValue]:
    """The cell that names each of ``rows`` as the list of its record shows the row, by
    the id of the row, for a place outside the table of that list. One read gives the
    pictures and the numbers of all rows, and one the states."""
    record = model.record
    template = record.title_description
    names = []
    if template:
        names.extend(field.name for field in record.fields if field.is_counted)
    if image := record.image_field:
        names.append(image.name)
    lookups = await get_lookups(model, names, rows, account)
    statuses = {}
    if record.name in app.manifest.subjects:
        identities = [(model.subject_type, str(row.id)) for row in rows]
        statuses = await app.get_statuses_for_subjects(db_session(), identities, account)
    cells = {}
    for row in rows:
        status = None
        if statuses:
            status = statuses[model.subject_type, str(row.id)]
        cells[row.id] = await get_list_row_cell(row, lookups, template, status)
    return cells


async def get_list_row_cell(
    row, lookups: dict, template: str, status: SubjectStatus | None
) -> ui.TextValue:
    """The cell that names ``row`` as the list of its record shows the row: its title
    as the link to its page, its picture, and its small line from ``template``. When the
    work on the row itself failed, the text of the failure in ``status`` takes the place
    of the small line."""
    cell = get_row_cell(row)
    if field := row.record.image_field:
        image = actions.read_value(type(row), field.name, row)
        if image and image.id not in lookups[field.name]:
            cell.image = ui.FileSummary.model_validate(image)
    failure = ""
    if status and status.state in STOPPED_STATES and not status.row:
        failure = status.failure
    if failure:
        cell.description = failure
    elif template:
        cell.description = await get_description(template, record=get_record_values(row, lookups))
    return cell


def get_row_cell(row) -> ui.TextValue:
    """The cell that names ``row``: its title or key. It opens the page of the row when
    the row has one. A row with no page can have the address of a site as its name, and
    the cell then opens that site."""
    # The loader makes only a record with a page a subject.
    # ast-grep-ignore: rule-3
    if isinstance(row, models.StoredSubject):
        return ui.TextValue(row.key, link=ui.Link(subject=row))
    title = get_row_title(row.record, row)
    address = get_web_address(title)
    return ui.TextValue(title, link=address and ui.Link(url=title))


def get_cells(
    model, columns: list[str], lookups: dict, row, *, is_record_list: bool = False
) -> dict:
    """The cells of ``row`` in ``columns``, by the name of the column. A title or key
    opens the page of its row when it has one. This also applies to the title or key of
    a linked row. In the record list, a ``many`` field typed with a record gives one cell
    for each row that it lists, with the picture of that row. A path through a list has
    no cell here: the table writes it."""
    fields = model.record.fields_by_name
    cells = {}
    for name in columns:
        if "." in name:
            continue
        if name == "status":
            cells[name] = get_row_status(model.record, row)
            continue
        if name == "key" or fields[name].key or fields[name].title:
            cells[name] = get_row_cell(row)
            continue
        field = fields[name]
        if field.many and field.type in model.records:
            if not is_record_list:
                cells[name] = ui.NumberValue(lookups[name].get(row.id, 0))
                continue
            chips = []
            image = model.records[field.type].image_field
            for item in lookups[name].get(row.id, []):
                chip = get_row_cell(item)
                if image and (file := actions.read_value(type(item), image.name, item)):
                    chip.image = ui.FileSummary.model_validate(file)
                chips.append(chip)
            cells[name] = chips
        elif field.type in model.records:
            linked = lookups[name].get(actions.read_value(model, name, row))
            cells[name] = linked[1] if linked else ui.TextValue("")
        elif field.type == "user":
            cells[name] = ui.TextValue(lookups[name].get(actions.read_value(model, name, row), ""))
        elif field.type == "approval":
            values = {
                column: actions.read_value(model, column, row) for column in [name, *field.covers]
            }
            cells[name] = get_value_cell(field, model.record.get_approval(field, values))
        elif field.type == "file":
            file = actions.read_value(model, name, row)
            if not file:
                cells[name] = ui.TextValue("")
            elif file.id in lookups[name]:
                cells[name] = ui.TextValue(FILE_GONE)
            else:
                cells[name] = ui.TextValue(file.name, link=ui.Link(url=file.url))
        elif field.is_counted:
            cells[name] = get_value_cell(field, lookups[name][row.id])
        else:
            cells[name] = get_value_cell(field, actions.read_value(model, name, row))
    return cells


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

    Declare Overview when the column has several entries or a person can start a
    workflow without a row. Declare each app view, each record list and its add page
    if the record has an add form. Put the lists and views in column order. A list
    and the home page or tab that shows it take the same view and month parameters. Keep
    each page that the package declares at the same path and the navigation that
    the package gives the app."""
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

    def declare_view(view: spec.AppView) -> PageRoute:
        async def read_view() -> ui.Page:
            return await get_list_page(app, manifest, records[view.table.rows], view=view)

        return declare_page(f"/{view.name}", f"view:{view.name}", view.label, read_view)

    def declare_list(record: spec.Record) -> PageRoute:
        name = models.snake_name(record.name)
        title = f"Add {record.get_label().lower()}"
        kinds = tuple(view.kind for view in record.views) or ("table",)

        def make_list_page(*, is_home: bool) -> PageFunction:
            """The page function of the list. Its address takes one of the kinds of
            view of this record, and the month of a calendar."""

            async def read_list(
                view: Literal[kinds] | None = None, month: Month | None = None
            ) -> ui.Page:
                return await get_list_page(
                    app,
                    manifest,
                    record,
                    kind=view or "",
                    month=month,
                    is_home=is_home and not view and not month,
                )

            return read_list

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

        if not manifest.has_overview and record.views:
            # The home page of an app with one list is that list. The switch and the
            # month controls change its address, so it takes the same parameters.
            app._get_home_page = staticmethod(make_list_page(is_home=True))
        listing = declare_page(
            f"/{name}", f"list:{name}", record.get_list_label(), make_list_page(is_home=False)
        )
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
        """The page function for Overview, Activity or one list tab of a row."""
        if field and records[field.type].views:
            kinds = tuple(view.kind for view in records[field.type].views)

            async def read_row(
                row_id: int, view: Literal[kinds] | None = None, month: Month | None = None
            ) -> ui.Page:
                """The list tab of a row in the view and month of its address."""
                return await get_record_page(
                    app, manifest, record, row_id, field, kind=view or "", month=month
                )

        else:

            async def read_row(row_id: int) -> ui.Page:
                """The row page or tab that takes only a row id."""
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
    pages = {name: declare_list(records[name]) for name in manifest.navigation_record_names}
    for view in manifest.views:
        pages[view.name] = declare_view(view)
    navigation.extend(pages[name].name for name in manifest.navigation_names)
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
    kind: str = "",
    month: date | None = None,
    is_activity: bool = False,
) -> ui.Page:
    """The page of the row ``row_id`` of ``record``, for the caller. A row with a sign-in
    of another person is a row that does not exist. Each tab shows the path and the
    count of visible rows in each list. When a workflow works on the record, the
    page follows the row and shows its status. The line under the title is the
    ``description`` of the entry of ``columns`` that names its title field.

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

    A tab for ``list_field`` shows the view and switch of the listed record for
    this row. Its address selects the ``kind`` of view and the calendar ``month``. With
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
    parents = await list_parent_links(app, manifest, record, row)
    counts = {}
    for field in record.fields:
        if field.many and field.type in records:
            visible = getattr(module, field.type).select_visible_rows(account, row)
            count = select(func.count()).select_from(visible)
            counts[f"{model.subject_type}.{field.name}"] = count.scalar_subquery()
    tab_counts = {}
    if counts:
        totals = (await session.execute(select(*counts.values()))).one()
        tab_counts = dict(zip(counts, totals, strict=True))
    status = get_row_status(record, row) if record.name in subjects else None
    is_refreshed_with_dock = bool(manifest.get_listed_subjects(record))
    description = ""
    if template := record.title_description:
        counted = [field for field in record.fields if field.is_counted]
        numbers = await get_counts(model, counted, [row.id], account)
        description = await get_description(template, record=get_record_values(row, numbers))
    if is_activity:
        return RecordPage(
            str(row),
            description=description,
            parents=parents,
            status=status,
            tab_counts=tab_counts,
            is_refreshed_with_dock=is_refreshed_with_dock,
            blocks=[ui.Card(blocks=[ui.SubjectActivity(row)])],
        )
    if list_field:
        listed = getattr(module, list_field.type)
        section, filters, is_refreshed = await get_list_section(
            app, listed, account, kind=kind, month=month, owner=row
        )
        return RecordPage(
            str(row),
            description=description,
            parents=parents,
            status=status,
            tab_counts=tab_counts,
            is_refreshed_with_dock=is_refreshed_with_dock or is_refreshed,
            filters=filters,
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
    lookups = await get_lookups(model, [*columns, *files, *edited], [row], account)
    cells = get_cells(model, columns, lookups, row)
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
            questions = [subject for subject, needs_answer, *_ in attention if needs_answer]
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
        row_values = get_record_values(row, lookups)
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
        description=description,
        parents=parents,
        status=status,
        tab_counts=tab_counts,
        is_refreshed_with_dock=is_refreshed_with_dock,
        question_links=question_links,
        blocks=[*strip, ui.Section(name="row", blocks=blocks), *links],
        controls=controls,
    )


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
            _, linked = lookups[entry.name][held]
            for option in field.options:
                if option.value == value:
                    option.link = linked.link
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
