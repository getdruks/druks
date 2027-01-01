"""The pages that Druks makes for an App file."""

import dataclasses
import re
import sys
from calendar import monthrange
from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from datetime import date, datetime, timedelta
from types import ModuleType
from typing import Literal
from zoneinfo import ZoneInfo

import pydantic
import pydantic_core
from sqlalchemy import (
    CTE,
    Row,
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
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement

from druks import models, registry, ui
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.apps import App
from druks.db import db_session
from druks.durable.enums import STOPPED_STATES, RunState
from druks.durable.models import Run
from druks.durable.schemas import SubjectStatus
from druks.exceptions import ObjectNotFound
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord
from druks.ui import constants as ui_constants
from druks.ui.blocks import get_status_word
from druks.ui.page import PageFunction, PageRoute

from . import actions, constants, python_types, schemas, spec
from .datastructures import BodyEntry
from .models import get_rendered_text, get_time_text


async def get_overview_page(app: type[App]) -> ui.Page:
    """Overview, the home page of an app with more than one entry in its column, or with
    a workflow that a person starts without a row. It shows questions for the caller, the
    rows whose work failed, the rows that come next in each list with a calendar, and
    the newest runs of those workflows. Its header has the buttons that start them. The
    numbers of the app stand above it all."""
    manifest = app.manifest
    account = await Account.get_current(db_session())
    questions, failures, has_stops = await get_overview_rows(app, account)
    blocks = []
    for title, detail, rows in (
        (ui_constants.NEEDS_YOU, "Question", questions),
        ("Failed or stopped" if has_stops else ui_constants.FAILED, "Status", failures),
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
    sections = [ui.Section(name="attention", blocks=blocks or [ui.Text("Nothing needs you.")])]
    sections.extend(await list_calendar_sections(app, account))

    controls = []
    if workflows := manifest.overview_workflows:
        module = sys.modules[f"{app.package}.manifest"]
        records = {record.name: record for record in manifest.records}
        services = registry.service_registry.list_sign_in_services()
        form_starts = list_form_starts(workflows, records)
        controls = await list_start_actions(module, form_starts, records, services)
        if len(controls) > 2:
            controls = [ui.Menu("Start a task", controls)]

        # Activity lists only the work on a row, so these runs show here.
        kinds = [f"{app.name}.{workflow.name}" for workflow in workflows]
        rows = []
        recent = await Run.list_recent(db_session(), kinds, account, constants.RECENT_RUNS)
        approvals = await Run.approval_answers(db_session(), recent)
        for run in recent:
            word, tone = constants.RECENT_STATES[run.state]
            if run.state == RunState.PARKED and run.input_request:
                approver = run.input_request.get("approver") or run.account.username
                word = get_status_word(
                    run.input_gate,
                    run.state,
                    is_approval=bool(run.input_request.get("approves")),
                    waiting_for=approver if account and approver != account.username else None,
                )
            if run.id in approvals:
                word = get_status_word(None, run.state, approved=approvals[run.id])
                if not approvals[run.id]:
                    tone = "neutral"
            link = ui.Link(url=f"/runs/{run.id}")
            rows.append(
                ui.TableRow(
                    [
                        ui.TextValue(run.label, link=link),
                        ui.StatusValue(word, tone=tone),
                        ui.TimeValue(run.created_at),
                        ui.TextValue("Open", link=link),
                    ]
                )
            )
        if rows:
            columns = [
                ui.TableColumn(""),
                ui.TableColumn("Status"),
                ui.TableColumn("Started"),
                ui.TableColumn("", align="end"),
            ]
            table = ui.Table(columns=columns, rows=rows)
            sections.append(ui.Section(name="recent", title="Recent activity", blocks=[table]))

        for workflow in workflows:
            if holds_rows_in_a_row(actions.list_start_entries(workflow, records)):
                label = workflow.get_label()
                sections.append(
                    ui.Text(f"“{label}” is started from Chat: a form cannot hold its inputs.")
                )
        start_entries = [entry for _, entries in form_starts for entry in entries]
        sections.extend(list_sign_in_links(app, start_entries, services))
    if metrics := await get_app_metrics(app, account):
        sections.insert(0, metrics)
    return schemas.ListPage(
        app.title,
        description=app.description,
        controls=controls,
        blocks=sections,
        is_refreshed_with_dock=True,
    )


async def get_app_metrics(app: type[App], account: Account | None) -> ui.Metrics | None:
    """The ``metrics`` of the App file, which stand on top of Overview, of each record
    list and of each app view. They count the rows that ``account`` sees, each field of
    the app in the same query. A description reads each number as ``app.<name>``."""
    manifest = app.manifest
    if manifest.metrics:
        module = sys.modules[f"{app.package}.manifest"]
        columns = []
        for field in manifest.fields:
            model = getattr(module, field.path.partition(".")[0])
            columns.append(model.select_counted_field(field, account).scalar_subquery())
        numbers = (await db_session().execute(select(*columns))).one()
        zone = ZoneInfo(Account.get_local_timezone(account))
        values = {}
        cells = {}
        for field, number in zip(manifest.fields, numbers, strict=True):
            values[field.name] = number
            cells[field.name] = get_value_cell(field, number, zone)
        return await get_metrics(manifest, cells, app=values)


async def get_metrics(
    holder: spec.App | spec.Record, cells: dict[str, ui.Value], **context: dict
) -> ui.Metrics:
    """The ``metrics`` of ``holder``, the app or a record. ``cells`` gives what each
    number shows, by the name of its field. ``context`` gives what the descriptions read:
    ``app`` or ``record``, with the value of each field by name. A description is empty
    when its template cannot give a text."""
    fields = {field.name: field for field in holder.fields}
    metrics = []
    for entry in holder.metrics:
        field = fields[entry.field]
        description = await get_rendered_text(entry.description, **context)
        cell = cells[field.name]
        if not cell.to_text():
            cell = ui.TextValue("None yet")
        metrics.append(
            ui.Metric(
                entry.label or field.get_label(holder.name),
                cell,
                description=description,
            )
        )
    return ui.Metrics(metrics)


def get_runs_needing_attention(
    app: type[App],
    subject_types: Sequence[str],
    account: Account | None,
) -> Subquery:
    """The rows of ``app`` that need the caller or have stopped. A question for someone
    else still takes precedence over a failure on the same row."""
    status_runs = Run.get_status_runs([workflow.kind for workflow in app.workflows.all()], account)
    return (
        select(status_runs)
        .where(
            status_runs.c.subject_app == app.name,
            status_runs.c.subject_type.in_(subject_types),
            status_runs.c.needs_answer | status_runs.c.state.in_(STOPPED_STATES),
        )
        .subquery()
    )


def get_records_by_model(app: type[App]) -> dict[type[models.StoredSubject], spec.Record]:
    """The records whose rows have pages, keyed by their table class."""
    module = sys.modules[f"{app.package}.manifest"]
    names = app.manifest.records_with_pages
    return {
        getattr(module, record.name): record
        for record in app.manifest.records
        if record.name in names
    }


async def get_rows_by_identity(
    app: type[App], identities: Sequence[tuple[str, str, str]], account: Account | None
) -> dict[tuple[str, str, str], models.StoredSubject]:
    """The rows with a page that ``account`` sees among ``identities``, each the app, the
    subject type and the id of a row, by that identity. A row of another app with the
    same type and id is not among them. One statement reads the rows of a record."""
    rows = {}
    for model in get_records_by_model(app):
        ids = [
            int(row_id)
            for subject_app, subject_type, row_id in identities
            if (subject_app, subject_type) == (app.name, model.subject_type)
        ]
        if ids:
            statement = select(model).where(model.is_visible_to(account), model.id.in_(ids))
            for row in await db_session().scalars(statement):
                rows[app.name, model.subject_type, str(row.id)] = row
    return rows


def list_identities(runs: Sequence[Row]) -> dict[type[App], list[tuple[str, str, str]]]:
    """The app, the subject type and the id of the subject of each of ``runs``, by the App
    file of the workflow of the run."""
    identities = defaultdict(list)
    for run in runs:
        name = registry.get_workflow(run.kind).app
        if name and run.subject_id:
            app = registry.get_app(name)
            if app.has_app_file:
                identities[app].append((run.subject_app, run.subject_type, run.subject_id))
    return identities


def has_row_page(
    work: CTE | Subquery, app: type[App], subject_types: Sequence[str]
) -> ColumnElement[bool]:
    """Whether ``work`` is on a row with a page, a row of ``app`` of one of
    ``subject_types``. The dock and Overview both read it, so that they count the same
    questions."""
    return (
        work.c.subject_id.is_not(None)
        & (work.c.subject_app == app.name)
        & work.c.subject_type.in_(subject_types)
    )


async def list_rows_needing_attention(
    app: type[App], account: Account | None
) -> list[tuple[models.StoredSubject, bool, datetime, str, str, str]]:
    """The rows that need the caller, longest wait first, and the rows that failed. Each
    has whether it needs the caller, since when, and the id and the kind of its run.
    Only the work that gives a row its status counts. Skip a row whose
    question waits for someone else. Work can outlive a row, so include
    only rows that the caller can still open."""
    subject_types = [model.subject_type for model in get_records_by_model(app)]
    work = get_runs_needing_attention(app, subject_types, account)
    since = case((work.c.needs_answer, work.c.input_requested_at), else_=work.c.updated_at)
    statement = select(
        work.c.subject_type,
        work.c.subject_id,
        work.c.needs_answer,
        since,
        work.c.run_id,
        work.c.kind,
        work.c.state,
    ).order_by(since, work.c.run_id)
    runs = (await db_session().execute(statement)).all()
    identities = [(app.name, subject_type, subject_id) for subject_type, subject_id, *_ in runs]
    visible_rows = await get_rows_by_identity(app, identities, account)
    rows = []
    for subject_type, subject_id, *work_facts in runs:
        if row := visible_rows.get((app.name, subject_type, subject_id)):
            rows.append((row, *work_facts))
    return rows


async def get_overview_rows(
    app: type[App], account: Account | None
) -> tuple[list[ui.TableRow], list[ui.TableRow], bool]:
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
    attention = await list_rows_needing_attention(app, account)
    rows_by_model = {}
    for row, *_ in attention:
        rows_by_model.setdefault(type(row), []).append(row)
    cells = {}
    for model, rows in rows_by_model.items():
        cells[model] = await get_list_title_cells(app, model, rows, account)

    has_stops = False
    for row, needs_answer, since, run_id, kind, state in attention:
        link = ui.Link(subject=row)
        cell = cells[type(row)][row.id]
        if needs_answer:
            label = app.workflows.get(kind).get_label()
            questions.append((since, run_id, cell, label, link))
        else:
            has_stops |= state in (RunState.CANCELLED, RunState.ORPHANED)
            failures.append(
                ui.TableRow(
                    [
                        cell,
                        get_row_status(row),
                        ui.TimeValue(since),
                        ui.TextValue("Open", link=link),
                    ]
                )
            )

    subject_types = [model.subject_type for model in get_records_by_model(app)]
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
    ).where(open_work.c.needs_answer, ~has_row_page(open_work, app, subject_types))

    for moment, run_id, key, kind in await session.execute(statement):
        label = app.workflows.get(kind).get_label()
        link = ui.Link(url=f"/runs/{run_id}")
        if key:
            questions.append((moment, run_id, ui.TextValue(key), label, link))
        else:
            questions.append((moment, run_id, ui.TextValue(label), ui_constants.NEEDS_YOU, link))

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
    return question_rows, failures, has_stops


async def list_calendar_sections(app: type[App], account: Account | None) -> list[ui.Section]:
    """What comes next in each list of the column that has a calendar: one section for
    each such record with a time from now, in the order of the column. Its table shows
    the next five times, soonest first, each with its row as the list shows it: the
    hour under its day, the row, and the state of a row that a workflow works on. A row
    with two times from now is there two times. The title is the label of the time
    field and "next", and "Calendar" in the head opens the calendar of the list."""
    manifest = app.manifest
    session = db_session()
    module = sys.modules[f"{app.package}.manifest"]
    sections = []
    for record_name in manifest.navigation_record_names:
        model = getattr(module, record_name)
        record = model.record
        if not any(view.calendar for view in record.views):
            continue
        calendar = record.get_view("calendar").calendar
        now = datetime.now(ZoneInfo(Account.get_local_timezone(account)))
        statement = model.select_calendar_rows(account, calendar, start=now).limit(5)
        entries = (await session.execute(statement)).all()
        if not entries:
            continue
        rows = {row.id: row for row, _ in entries}
        cells = await get_list_title_cells(app, model, list(rows.values()), account)
        first, dot, last = calendar.time.partition(".")
        field = record.fields_by_name[first]
        if dot:
            field = model.records[field.type].fields_by_name[last]
        labels = {"time": field.get_label(record.name), "title": record.get_label()}
        has_state = record.name in manifest.subjects
        if has_state:
            labels["status"] = "Status"
        table_rows = []
        for row, moment in entries:
            day = moment.astimezone(now.tzinfo).date()
            values = [ui.TextValue(get_time_text(moment, now.tzinfo, day)), cells[row.id]]
            if has_state:
                values.append(get_row_status(row))
            table_rows.append(ui.TableRow(values, group=get_day_group(day, now.date())))
        link = get_list_link(app, record)
        sections.append(
            ui.Section(
                name=f"next_{models.snake_name(record.name)}",
                title=f"{record.get_list_label()} coming up",
                controls=[ui.Link("Open calendar", page=link.page, arguments={"view": "calendar"})],
                blocks=[ui.Table(columns=list_table_columns(labels, "title"), rows=table_rows)],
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
    records = get_records_by_model(app)
    subject_types = [model.subject_type for model in records]

    def get_list_path(record: spec.Record) -> ColumnElement:
        if record.name in manifest.navigation_record_names:
            link = get_list_link(app, record)
            return literal(link.get_address(app.name, app.page_routes.all()))
        table = getattr(module, record.name).__table__
        paths = []

        for owner in manifest.records:
            if owner.find_list_of(record):
                parent = getattr(module, owner.name).__table__
                paths.append(
                    select(get_list_path(owner))
                    .where(parent.c.id == table.c[owner.link_column])
                    .scalar_subquery()
                )
        return func.coalesce(*paths) if paths else null()

    counts = [
        select(literal(app.name), literal(home), func.count())
        .where(
            waiting.c.app == app.name,
            ~has_row_page(waiting, app, subject_types),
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
                waiting.c.subject_app == app.name,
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
    record: spec.Record,
    *,
    add_entries: Sequence[BodyEntry] = (),
    view: spec.AppView | None = None,
    view_kind: str | None = None,
    month: date | None = None,
    is_home: bool = False,
) -> ui.Page:
    """The list of ``record``, or a ``view`` of the app over its rows. The list opens
    the first of the ``views`` of the record unless ``view_kind`` names another, and a
    switch selects the view when the record has more than one. The calendar shows the
    visible rows in the weeks of ``month``, by default the month of today for the caller.
    A chart shows up to 100 points in category order, one for each visible row with
    all its numbers. A pie needs positive numbers. A timeline shows the last 100
    visible rows with a time, oldest first. The table shows at most 100 rows that
    the caller sees and sets the groups and the order inside each group.
    A view of the app gives its own title and description and has
    no add control. Its grouped table has a heading that names the field.
    A table of a record that a workflow works on follows its rows
    and can have an add form. The ``columns`` of the record give the columns, as
    ``list_columns`` says, and ``get_cells`` gives the cells of a row.

    The page of a row shows the rows that it lists. The list page includes those
    rows too. The list opens short add forms in a dialog and links to other add forms.
    Only the home page opens the row when the caller sees exactly one.
    The shell reads the list again with the dock for a calendar, a chart, a timeline,
    a long table, a row that can name a row that it lists, a number that Druks counts
    over other rows, or the numbers of the app above the list."""
    module = sys.modules[f"{app.package}.manifest"]
    model = getattr(module, record.name)
    session = db_session()
    account = await Account.get_current(session)
    list_link = None

    if is_home:
        # A view can leave out rows that have no number or time.
        visible = select(model).where(model.is_visible_to(account)).limit(2)
        rows = list(await session.scalars(visible))
        if len(rows) == 1:
            [row] = rows
            return schemas.RedirectPage(row.key, redirect=ui.Link(subject=row))
        if not rows and add_entries:
            # A refresh of the empty home page would open the first row.
            list_link = get_list_link(app, record)

    heading = ""
    controls = []
    filters = []
    if view:
        title = view.get_label()
        description = view.description or ""
        shown = spec.RecordView(table=view.table)
        if group_field := record.fields_by_name.get(view.table.group):
            heading = f"By {spec.in_sentence(group_field.get_label(record.name))}"
    else:
        title = record.get_list_label()
        description = record.description or ""
        shown = record.get_view(view_kind)
        if switch := get_view_switch(record, shown):
            filters.append(switch)
        pages = get_pages_by_path(app.page_routes.all())
        if add_page := pages.get(f"/{models.snake_name(record.name)}/add"):
            controls.append(ui.Link(add_page.label, page=add_page.name, tone="primary"))
        elif add_entries:
            services = registry.service_registry.list_sign_in_services()
            fields = [
                await get_form_field(module, entry, model.records, services)
                for entry in add_entries
            ]
            controls.append(
                ui.Action(
                    label=record.action_label("Add"),
                    operation=actions.get_record_operation("add", record),
                    fields=fields,
                    tone="primary",
                    link=list_link,
                )
            )
    section, is_refreshed_with_dock = await get_list_section(
        app, model, shown, account, month=month, heading=heading, can_add=bool(controls)
    )
    blocks = [section]
    if metrics := await get_app_metrics(app, account):
        blocks.insert(0, metrics)
    # The table follows its rows, and the numbers of the app count other rows too.
    return schemas.ListPage(
        title,
        description=description,
        controls=controls,
        filters=filters,
        blocks=blocks,
        list_plural=record.get_plural() if shown.table else "",
        is_refreshed_with_dock=bool(is_refreshed_with_dock or metrics),
    )


def get_view_switch(record: spec.Record, shown: spec.RecordView) -> ui.RadioField | None:
    """The switch between the views of the list of ``record``, on ``shown``, when the
    record has more than one."""
    if len(record.views) > 1:
        labels = {
            "table": "List",
            "calendar": "Calendar",
            "chart": "Chart",
            "timeline": "Timeline",
        }
        # The first view opens with no value in the address.
        values = {view.kind: view.kind for view in record.views} | {record.views[0].kind: ""}
        options = [ui.Option(labels[kind], value=value) for kind, value in values.items()]
        return ui.RadioField(name="view", label="View", options=options, value=values[shown.kind])


async def get_list_section(
    app: type[App],
    model,
    view: spec.RecordView,
    account: Account | None,
    *,
    month: date | None,
    heading: str = "",
    can_add: bool = False,
    owner: models.StoredSubject | None = None,
) -> tuple[ui.Section, bool]:
    """The rows of ``model`` in ``view`` under ``heading``, and whether the shell reads
    the page again with the dock. A tab shows only the visible rows that ``owner`` lists.
    It keeps the row detail in the table and the add form below the view when a new
    row can link to its owner."""
    manifest = app.manifest
    record = model.record
    name = models.snake_name(record.name)
    follows = None
    if record.name in manifest.subjects:
        follows = model
    # The stream of the rows tells the shell only that a table changed.
    is_refreshed_with_dock = True
    empty = None
    if view.calendar:
        month = month or datetime.now(ZoneInfo(Account.get_local_timezone(account))).date()
        block = await get_calendar(app, model, view.calendar, month, account, owner)
    elif view.chart:
        block = await get_chart(model, view.chart, account, owner)
        if not block.categories:
            block = empty = get_empty_state(model, owner)
    elif view.timeline:
        block = await get_timeline(app, model, view.timeline, account, owner)
        if not block.items:
            block = empty = get_empty_state(model, owner)
    else:
        work = get_runs_needing_attention(app, [name], account)
        statement = model.select_list_rows(account, work, view.table, owner)
        if not owner:
            # A tab shows each row that its owner lists. A list shows the first rows,
            # and an extra row means the board stream can miss a change to the list.
            statement = statement.limit(models.BOARD_LIMIT + 1)
        rows = list(await db_session().scalars(statement))
        # A row can name a row that it lists, and it can show a number over the rows of
        # another record. The table follows only its own rows.
        is_refreshed_with_dock = bool(
            manifest.list_listed_subjects(record) or record.counted_fields
        )
        if not owner and len(rows) > models.BOARD_LIMIT:
            is_refreshed_with_dock = True
            rows = rows[: models.BOARD_LIMIT]
        block = await get_table(app, model, rows, view.table, account, owner)
        empty = block.empty

    if empty and not owner:
        place = "here"
        if view.chart or view.timeline:
            place = "on the chart" if view.chart else "on the timeline"
        parent = next(
            (other for other in model.records.values() if other.find_list_of(record)), None
        )
        creator = None
        if parent:
            field = parent.find_list_of(record)
            creator = next(
                (
                    workflow
                    for workflow in manifest.workflows
                    if workflow.record == parent.name
                    and any(
                        output.name == field.name
                        for step in workflow.steps
                        for output in step.outputs
                    )
                ),
                None,
            )
        if can_add:
            empty.description = f"Add the first {record.get_singular()} to see it {place}."
        elif creator:
            empty.description = (
                f"{record.get_list_label()} appear {place} when “{creator.get_label()}” is done."
            )
        elif parent:
            empty.description = (
                f"{record.get_list_label()} are added from the page of their "
                f"{parent.get_singular()}."
            )
        else:
            empty.description = "You cannot add one on this page."
        if view.table:
            for other in record.views:
                if timed := other.calendar or other.timeline:
                    field = record.fields_by_name[timed.time.partition(".")[0]]
                    kind = "calendar" if other.calendar else "timeline"
                    label = field.get_label(record.name)
                    empty.description += f" Once “{label}” is set, it also shows on the {kind}."
    blocks = [block]
    if owner:
        name = f"list_{owner.record.find_list_of(record).name}"
        if follows and (link := find_owner_link(record, owner.record, manifest, model.records)):
            key = owner.read_value(owner.record.key_field.name)
            blocks += await get_add_blocks(app, record, arguments={link: key})
    section = ui.Section(name=name, title=heading, follows=follows, blocks=blocks)
    return section, is_refreshed_with_dock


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
    if links:
        # With two links to the owner, the add takes the list from the last one.
        return links[-1]


async def get_add_blocks(
    app: type[App],
    record: spec.Record,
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
    module = sys.modules[f"{app.package}.manifest"]
    records = {each.name: each for each in app.manifest.records}
    entries = [
        entry
        for entry in actions.list_add_entries(record, app.manifest, records)
        if entry.name not in arguments
    ]
    if holds_rows_in_a_row(entries):
        return []
    services = registry.service_registry.list_sign_in_services()
    title = f"Add {record.get_singular()}"
    fields = [await get_form_field(module, entry, records, services) for entry in entries]
    operation = actions.get_record_operation("add", record)

    if is_add_page:
        action = ui.Action(
            label=record.action_label("Add"),
            operation=operation,
            tone="primary",
            link=get_list_link(app, record),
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
        ui.Link(f"Connect {service.title}", url=getattr(app, service.slug).connect_url)
        for service in signs_in.values()
    ]


async def get_form_field(
    module, entry: BodyEntry, records: dict, services: dict, link: ui.Link | None = None
) -> ui.Field:
    """The field of a form for ``entry``, a value of the body of an add, an edit or a
    start, which starts with the ``default`` of the entry. A link to a row is a select.
    It shows each title, with the key when two titles are the same, and
    ``link`` opens the page of the row that it starts with.
    A user is a select of the usernames of
    ``actions.list_users``, a sign-in is a select of the sign-ins of the
    caller, as ``get_sign_in_field`` says, a service that lists accounts is a select of the
    names of its accounts and a file is an upload. Lists of agents and accounts use
    checkboxes. Other lists take one value per line. A value with ``fields`` is a table of rows, as
    ``get_rows_field`` says. ``services`` gives each sign-in service by its slug."""
    declaration = entry.declaration
    default = entry.default
    shared = {
        "name": entry.name,
        "label": entry.label,
        "help_text": entry.help or "",
        "is_required": entry.is_required,
    }
    help_lines = [entry.help or ""]
    low, high = declaration.minimum, declaration.maximum
    # ast-grep-ignore: rule-2 -- Either end of a range can be zero.
    if low is not None and high is not None:
        help_lines.append(f"From {low:g} to {high:g}.")
    elif low:
        help_lines.append(f"At least {low:g}.")
    # ast-grep-ignore: rule-2 -- A maximum of zero rules out positive numbers.
    elif high is not None:
        help_lines.append(f"At most {high:g}.")
    if declaration.max_length:
        help_lines.append(f"Up to {declaration.max_length:,} characters.")
    # ast-grep-ignore: rule-2 -- A limit of zero allows only an empty list.
    if declaration.max_items is not None:
        help_lines.append(f"At most {declaration.max_items}.")
    shared["help_text"] = " ".join(
        text
        for index, text in enumerate(help_lines)
        if text and (not index or not all(n in help_lines[0] for n in re.findall(r"[-\d,]+", text)))
    )
    if declaration.fields:
        return await get_rows_field(module, entry, records, services, shared)
    if declaration.type in services:
        return await get_sign_in_field(services[declaration.type], shared, default or "")
    if service := registry.service_registry.list_granted_account_services().get(declaration.type):
        accounts = await service.list_granted_accounts()
        options = [ui.Option(name, value=account_id) for account_id, name in accounts.items()]
        options.sort(key=lambda option: option.label.casefold())
        totals = Counter(option.label for option in options)
        seen = Counter()
        for option in options:
            if totals[option.label] > 1:
                seen[option.label] += 1
                option.label += f" · {seen[option.label]}"
        if not options:
            shared["help_text"] = f"Install {service.title} in Settings → Connections."
        if declaration.many:
            return ui.MultiSelectField(**shared, options=options, value=default or [])
        return ui.SelectField(**shared, options=options, value=default or "")
    if declaration.type == "agent":
        agents = await Agent.list_public(db_session())
        if declaration.choices:
            agents = [agent for agent in agents if agent.slug in declaration.choices]
        options = [ui.Option(spec.without_group(agent.name), value=agent.slug) for agent in agents]
        options.sort(key=lambda option: option.label.casefold())
        if declaration.many:
            return ui.MultiSelectField(**shared, options=options, value=default or [])
        return ui.SelectField(**shared, options=options, value=default or "")
    if declaration.type == "user":
        app = None
        # The Workflows page has no module, because a Workflow file has no app.
        if module:
            app = registry.get_app_by_module(module.__name__)
        users = await actions.list_users(db_session(), app)
        options = [ui.Option(user.username, value=user.username) for user in users]
        options.sort(key=lambda option: option.label.casefold())
        return ui.SelectField(**shared, options=options, value=default or "")
    if declaration.type == "file":
        return ui.UploadField(**shared, value=default)
    if declaration.choices:
        options = [
            ui.Option(spec.choice_label(choice), value=choice) for choice in declaration.choices
        ]
        if declaration.many:
            return ui.MultiSelectField(**shared, options=options, value=default or [])
        return ui.SelectField(**shared, options=options, value=default or "")
    if declaration.many:
        if "line" not in shared["help_text"].lower():
            shared["help_text"] = (shared["help_text"] + " One on each line.").strip()
        # ast-grep-ignore: rule-2 -- Zero, False and empty text each occupy a line.
        values = "\n".join(str(each) for each in default or [] if each is not None)
        return ui.TextAreaField(**shared, is_list=True, value=values)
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
        record = records[declaration.type]
        options = []
        for key, title in rows:
            text = title or (record.missing_title() if record.title_field else str(key))
            options.append(
                ui.Option(text, value=str(key), link=link if str(key) == default else None)
            )
        totals = Counter(option.label for option in options)
        for option in options:
            if totals[option.label] > 1:
                option.label += f" · {option.value}"
        options.sort(key=lambda option: option.label.casefold())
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
            BodyEntry(
                name=field.name,
                declaration=field,
                label=field.get_label(),
                help=field.help,
                is_required=field.is_required,
                default=None,
            ),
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
    account = await Account.get_current(db_session())
    connections = await service.list_for_account(account)
    options = [
        ui.Option(connection.login, value=connection.login)
        for connection in connections
        if connection.login
    ]
    options.sort(key=lambda option: option.label.casefold())
    if not options:
        shared = {
            **shared,
            "help_text": f"{service.title} is not connected.",
        }
    return ui.SelectField(**shared, options=options, value=value)


def list_columns(record: spec.Record, subjects: set) -> list[str]:
    """The columns of the list of ``record``, by name: its ``columns`` in their order,
    or else its title or key, each other field that a list cell can show, in the order
    of the file, and ``status``. A title field replaces the key, and comes first when
    ``columns`` leaves it out.
    A markdown field has no cell, because a list cell holds one line. The field with
    ``status: true`` has none either, because ``status`` shows it, and the field with
    ``image: true`` has none, because the picture before the title shows it. A hidden field
    has one only when ``columns`` names it. A record with no key or title field starts with
    ``key``, a name that no field takes. The row uses its fallback title, and
    that cell links the row to its page. A record outside ``subjects`` has no runs, so it
    has no ``status``."""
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
        first = record.naming_field
        shown = [
            field.name
            for field in record.fields
            if field is not first
            and not field.key
            and not field.is_status
            and not field.is_image
            and not field.is_hidden
            and field.type != "markdown"
        ]
        columns = [first.name if first else "key", *shown, "status"]
    if record.name in subjects:
        return columns
    return [name for name in columns if name != "status"]


def list_table_columns(
    labels: dict[str, str], naming_column: str, numbers: Collection[str] = ()
) -> list[ui.TableColumn]:
    """The columns of a table with ``labels``, by the name of the column. Each of
    ``numbers`` aligns at the end. So does the last column, unless it is
    ``naming_column``, the one that names the rows."""
    aligns = dict.fromkeys(numbers, "end")
    *_, last = labels
    if last != naming_column:
        aligns[last] = "end"
    return [
        ui.TableColumn(label, align=aligns.get(name, "start")) for name, label in labels.items()
    ]


async def get_table(
    app: type[App],
    model,
    rows: list,
    table: spec.Table,
    account: Account | None,
    owner: models.StoredSubject | None = None,
) -> ui.Table:
    """A table of ``rows``, rows of the record of ``model``, in the columns that
    ``list_columns`` gives. ``get_title_cells`` gives the cell that names a row, with its
    picture and its small line. A field that lists rows shows a chip for each of them, and
    a path through it shows their values as words. An entry of ``columns`` can give a
    column its label and the small line under its value. ``table`` gives each row its
    group: the value of a field with choices, the day of a time in the timezone of
    ``account``, the cell of the row that a link names, or the state of the row, in the
    order of ``get_status_words``. Under its day, a time shows the hour only.
    ``list_table_columns`` gives the columns. A field that holds one number, or a counted field,
    is one of its numbers. A path to an account of a service shows the name of the account.

    On the page of ``owner``, the table has the label of its list as the title, and each
    row opens the fields outside the columns, as ``get_row_details`` gives them."""
    record = model.record
    fields = record.fields_by_name
    columns = list_columns(record, app.manifest.subjects)
    titles = {"status": "Status", "key": record.get_label()}
    titles.update({name: field.get_label(record.name) for name, field in fields.items()})
    descriptions = {}
    paths = {}
    for entry in record.columns:
        name, dot, last = entry.field.partition(".")
        if dot:
            listed = model.records[fields[name].type]
            paths[entry.field] = listed.fields_by_name[last]
            label = paths[entry.field].get_label(listed.name)
            titles[entry.field] = f"{listed.get_label()} {spec.in_sentence(label)}"
        if entry.label:
            titles[entry.field] = entry.label
        if entry.description and entry.field in columns:
            descriptions[entry.field] = entry.description

    counted = record.counted_fields
    if not descriptions and not owner:
        # Only a template and the detail of a row read a number that has no column.
        counted = [field for field in counted if field.name in columns]
    statuses = await get_statuses_for_rows(app, model, rows, account)
    values = await model.get_row_values(db_session(), rows, account, counted)
    lines = await get_title_lines(app, model, rows, statuses, values, account)
    title_cells = await get_title_cells(model, rows, statuses, lines, account)
    title = ""
    details = {}
    if owner:
        title = owner.record.find_list_of(record).get_label()
        details = await get_row_details(app, model, columns, rows, values, account)

    group_field = fields.get(table.group)
    zone = ZoneInfo(Account.get_local_timezone(account))
    today = datetime.now(zone).date()
    if table.group == "status":
        words = get_status_words(model, rows, statuses)
        rows_by_id = {row.id: row for row in rows}
        rows = [rows_by_id[row_id] for row_id in words]
    naming_column = record.naming_field.name if record.naming_field else "key"
    names = [name for name in columns if name != naming_column]
    if group_field and group_field.name not in columns:
        names.append(group_field.name)
    lookups = await get_lookups(model, names, rows, account, has_chips=True)
    granted_account_services = registry.service_registry.list_granted_account_services()
    path_accounts = {
        name: await granted_account_services[field.type].list_granted_accounts()
        for name, field in paths.items()
        if field.type in granted_account_services
    }
    decimals = {
        name
        for name in descriptions
        if name in fields
        and fields[name].type == "number"
        and not fields[name].many
        and any(
            row_values.get(name) and not float(row_values[name]).is_integer()
            for row_values in values.values()
        )
    }
    table_rows = []
    for row in rows:
        group = ""
        day = None
        group_value = group_field and row.read_value(group_field.name)
        if group_value and group_field.type == "time":
            day = group_value.astimezone(zone).date()
            group = get_day_group(day, today)
        cells = get_cells(row, names, lookups, values[row.id], zone, day)
        if table.group == "status":
            group = words[row.id] or f"Other {record.get_plural()}"
        elif group_field and group_field.type in model.records:
            # A linked row that the caller does not see gives an empty cell, and only a
            # row with a page gives a link.
            cell = cells[group_field.name]
            group = cell if cell.link else cell.text
        elif group_value and group_field.choices:
            group = spec.choice_label(group_value)
        if group_field and not group:
            group = f"No {spec.in_sentence(group_field.get_label(record.name))}"

        for name, field in paths.items():
            held = lookups[name].get(row.id, [])
            if name in path_accounts:
                texts = [get_account_names(path_accounts[name], field, value) for value in held]
            else:
                texts = [
                    get_cell_text(get_value_cell(field, value, zone, day), zone) for value in held
                ]
            if len(texts) > 1:
                text = f"{', '.join(texts[:-1])} and {texts[-1]}"
            else:
                text = "".join(texts)
            cells[name] = ui.TextValue(text)
        for name in names:
            if name not in descriptions:
                continue
            description = await get_description(descriptions[name], record, values[row.id], account)
            if description:
                # Only a text has a line under it.
                cell = cells[name]
                link = None
                if type(cell) is ui.TextValue:
                    link = cell.link
                cells[name] = ui.TextValue(
                    get_cell_text(cell, zone, decimals=name in decimals),
                    description=description,
                    link=link,
                )
        cells[naming_column] = title_cells[row.id]
        key = ""
        if owner:
            key = str(row.id)
        table_rows.append(
            ui.TableRow(
                [cells[name] for name in columns],
                group=group,
                key=key,
                detail=details.get(row.id, ""),
            )
        )
    numbers = [name for name, field in fields.items() if field.type == "number" and not field.many]
    return ui.Table(
        title=title,
        columns=list_table_columns(
            {name: titles[name] for name in columns}, naming_column, numbers
        ),
        rows=table_rows,
        empty=get_empty_state(model, owner),
    )


async def get_row_details(
    app: type[App], model, columns: list[str], rows: list, values: dict, account: Account | None
) -> dict[int, str]:
    """What the table of a tab shows at the side for each of ``rows``, as Markdown, by the
    id of the row: its title, and each field with a value that has none of ``columns``. A
    field that lists rows shows their number. A row with a title field omits its key, and
    each row omits its hidden fields. ``values`` holds the counted numbers of each row."""
    record = model.record
    pages = app.page_routes.all()
    fields = [
        field
        for field in record.fields
        if field.name not in columns
        and not field.is_hidden
        and not (field.key and record.title_field)
    ]
    names = [field.name for field in fields]
    lookups = await get_lookups(model, names, rows, account)
    zone = ZoneInfo(Account.get_local_timezone(account))
    details = {}
    for row in rows:
        cells = get_cells(row, names, lookups, values[row.id], zone)
        parts = [f"## {escape_markdown(row.get_title(zone))}"]
        for field in fields:
            cell = cells[field.name]
            if field.type == "markdown":
                value = cell.text
            elif cell.value == "text" and cell.link:
                value = escape_markdown(cell.text)
                # The path of a page works when the installation has no public address.
                if address := cell.link.get_address(app.name, pages):
                    value = f"[{value}]({address})"
            else:
                text = get_cell_text(cell, zone)
                value = escape_markdown(text)
                # An escape inside a bare address becomes a part of the address.
                if get_web_address(text):
                    value = f"[{value}]({text})"
            if value:
                parts.extend([f"### {escape_markdown(field.get_label(record.name))}", value])
        details[row.id] = "\n\n".join(parts)
    return details


def get_empty_state(model, owner: models.StoredSubject | None) -> ui.EmptyState:
    return ui.EmptyState(f"No {model.record.get_plural()} yet" + ("." if owner else ""))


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
    visible = model.get_visible_rows(account, owner)
    moment = visible.c[timeline.time]
    statement = select(aliased(model, visible), moment).where(moment.is_not(None))
    if not owner:
        newest = [moment.desc(), visible.c.id.desc()]
        statement = statement.order_by(*newest).limit(models.BOARD_LIMIT)
    entries = (await db_session().execute(statement)).all()
    if not entries:
        return ui.Timeline()
    cells = await get_list_title_cells(app, model, [row for row, _ in entries], account)
    items = []
    # Two rows with the same time keep the order of their ids.
    for row, when in sorted(entries, key=lambda entry: (entry[1], entry[0].id)):
        cell = cells[row.id]
        items.append(
            schemas.RowItem(
                when=when,
                title=cell.text,
                description=cell.description,
                link=cell.link,
                description_link=cell.description_link,
            )
        )
    return ui.Timeline(items)


async def get_chart(
    model, chart: spec.Chart, account: Account | None, owner: models.StoredSubject | None = None
) -> ui.Chart:
    """The chart of the rows of ``model`` that ``account`` sees, or of the ones that
    ``owner`` lists: one point for each row, in the order of the category. With more than
    100 rows it shows the last 100, so a chart over time keeps the newest. A time is a
    category as its day and hour for ``account``, and an account of a service as its
    name. A row with no number for a series gives no point, and a pie takes only a row
    with a number above zero. The title names the one series. The legend names more than one."""
    fields = model.record.fields_by_name
    visible = model.get_visible_rows(account, owner)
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
    zone = ZoneInfo(Account.get_local_timezone(account))
    service = registry.service_registry.list_granted_account_services().get(category.type)
    accounts = await service.list_granted_accounts() if service and rows else {}
    categories = []
    for value, *_ in rows:
        if value and category.type == "time":
            value = get_time_text(value, zone)
        elif service:
            value = get_account_names(accounts, category, value)
        elif category.choices and value:
            value = spec.choice_label(value)
        # Zero is a category.
        # ast-grep-ignore: rule-2
        if value is None or value == "":
            value = f"No {spec.in_sentence(category.get_label(model.record.name))}"
        categories.append(str(value))
    series = []
    for index, field in enumerate(series_fields, start=1):
        points = [row[index] for row in rows]
        series.append(ui.ChartSeries(label=field.get_label(), points=points))
    title = ""
    if len(series) == 1:
        title = series[0].label
    return ui.Chart(
        kind=chart.kind,
        title=title,
        categories=categories,
        category_label=category.get_label(model.record.name),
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
    zone = ZoneInfo(Account.get_local_timezone(account))
    # The block shows whole weeks from Monday, with the days around the month.
    first = month.replace(day=1)
    last = month.replace(day=monthrange(month.year, month.month)[1])
    days = [first - timedelta(days=first.weekday()), last + timedelta(days=7 - last.weekday())]
    start, end = (datetime(day.year, day.month, day.day, tzinfo=zone) for day in days)
    statement = model.select_calendar_rows(account, calendar, start, end, owner)
    entries = (await session.execute(statement)).all()
    statuses = await get_statuses_for_rows(app, model, [row for row, _ in entries], account)
    words = {}
    for row, _ in entries:
        status = statuses.get(row.id)
        word = row_status_word(row, status)
        if word:
            tone = "neutral"
            if status and status.state and status.state != RunState.FINISHED:
                _, tone = constants.RECENT_STATES[status.state]
            words[row.id] = ui.StatusValue(word, tone=tone)
    items = [
        ui.TimelineItem(
            when=when,
            title=row.get_title(zone),
            link=get_title_link(row),
            status=words.get(row.id),
        )
        for row, when in entries
    ]
    return ui.Calendar(month, items)


def row_status_word(row, status: SubjectStatus | None) -> str:
    if not status:
        return ""
    default = get_row_status(row).default
    return get_status_word(
        status.gate,
        status.state,
        default=default,
        is_approval=status.is_approval,
        waiting_for=status.waiting_for,
        approved=status.approved,
    )


def get_status_words(model, rows: list, statuses: dict[int, SubjectStatus]) -> dict[int, str]:
    """The word that each row of ``rows`` shows from ``statuses``, by the id of the row, in
    the order of the groups of ``group: status``: "Needs you", "Failed", the word for
    work in progress, then the words of the ``status`` field in the order of its
    choices, then its other words in their order, and the rows with no word last. The
    rows of one group keep the order of ``rows``."""
    words = {row.id: row_status_word(row, statuses[row.id]) for row in rows}
    waiting = sorted({word for word in words.values() if word.startswith("Waiting for ")})
    heads = [
        ui_constants.NEEDS_YOU,
        ui_constants.NEEDS_APPROVAL,
        *waiting,
        ui_constants.FAILED,
        ui_constants.WORKING,
        ui_constants.STOPPED,
    ]
    field = model.record.status_field
    if field:
        heads.extend(spec.choice_label(choice) for choice in field.choices)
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
    written = day.strftime("%a %-d %b" if day.year == today.year else "%a %-d %b %Y")
    return prefixes.get((day - today).days, "") + written


def get_account_names(accounts: dict[str, str], field: spec.Entry, value) -> str:
    """The names in ``accounts`` of the accounts that ``value`` of ``field`` holds: one ID,
    or with ``many`` a list of IDs. Never show an ID for a missing account."""
    ids = (value or []) if field.many else [value]
    return ", ".join(accounts.get(each) or "Account removed" for each in ids if each)


def get_cell_text(cell: ui.Value, zone: ZoneInfo, *, decimals: bool = False) -> str:
    """The words of ``cell``, for a place that shows a text: a value of a path through a
    list, and a value with a small line under it. A text with a link is its words
    alone."""

    def format_number(number: float) -> str:
        places = 0 if not decimals and number.is_integer() else 2
        return f"{number:,.{places}f}".replace("-", "−")

    return cell.to_text(
        format_number=format_number, format_time=lambda when: get_time_text(when, zone)
    )


def escape_markdown(text: str) -> str:
    """Keep plain words literal in a Markdown panel."""
    marks = r"\`*_<>#|~[]"
    return text.translate(str.maketrans({mark: f"\\{mark}" for mark in marks}))


async def get_lookups(
    model, names: list[str], rows: list, account: Account | None, *, has_chips: bool = False
) -> dict:
    """What the cells of ``rows`` in ``names`` read from another table, by the name of the
    column. A link gives the linked rows that ``account`` sees by their ids, a ``user``
    field the usernames by the ids of the accounts, a field typed with a service that lists
    accounts the names of its accounts by their ids, and a ``file`` field the ids of the
    files that someone deleted. A field that lists rows holds no column. It gives the cell of
    each row by its id: the number of the listed rows that ``account`` sees, or with
    ``has_chips`` a chip for each of them. A path through such a field gives the different
    values of its last field, in their order, by the id of the row."""
    session = db_session()
    record = model.record
    fields = record.fields_by_name
    ids = [row.id for row in rows]
    lookups = {}
    granted_account_services = registry.service_registry.list_granted_account_services()
    for name in names:
        first, _, last = name.partition(".")
        if first == "status":
            continue
        field = fields[first]
        if service := granted_account_services.get(field.type):
            lookups[name] = await service.list_granted_accounts()
            continue
        if field.type == "file":
            file_ids = [file.id for row in rows if (file := row.read_value(name))]
            lookups[name] = await FileRecord.list_deleted_ids(session, file_ids)
            continue
        if field.type == "agent":
            lookups[name] = {
                agent.slug: spec.without_group(agent.name)
                for agent in await Agent.list_public(session)
            }
            continue
        if field.type == "user":
            users = [row.read_value(name) for row in rows]
            usernames = await session.execute(
                select(Account.id, Account.username).where(Account.id.in_(users))
            )
            lookups[name] = dict(usernames.all())
            continue
        if field.type not in model.records:
            continue
        listed = model.get_model(field.type)
        visible = listed.get_visible_rows(account)
        listed_row = aliased(listed, visible)
        if not field.many:
            linked_ids = [row_id for row in rows if (row_id := row.read_value(name))]
            linked_rows = await session.scalars(
                select(listed_row).where(visible.c.id.in_(linked_ids))
            )
            lookups[name] = {linked.id: linked for linked in linked_rows}
            continue

        owner_id = visible.c[record.link_column]
        if last:
            value = listed.get_field_value(listed.record.fields_by_name[last], visible, account)
            statement = (
                select(owner_id, value)
                .where(owner_id.in_(ids), value.is_not(None))
                .distinct()
                .order_by(owner_id, value)
            )
            lookups[name] = {}
            for row_id, value in await session.execute(statement):
                lookups[name].setdefault(row_id, []).append(value)
        elif has_chips:
            statement = (
                select(owner_id, listed_row)
                .where(owner_id.in_(ids))
                .order_by(owner_id, visible.c.id)
            )
            entries = (await session.execute(statement)).all()
            pictures = await listed.get_pictures(session, [each for _, each in entries])
            lookups[name] = {row_id: [] for row_id in ids}
            for row_id, each in entries:
                chip = ui.TextValue(
                    each.get_title(ZoneInfo(Account.get_local_timezone(account))),
                    link=get_title_link(each),
                    image=pictures.get(each.id),
                )
                lookups[name][row_id].append(chip)
        else:
            statement = select(owner_id, func.count()).where(owner_id.in_(ids)).group_by(owner_id)
            counts = dict((await session.execute(statement)).all())
            lookups[name] = {row_id: ui.NumberValue(counts.get(row_id, 0)) for row_id in ids}
    return lookups


def get_row_status(row: models.StoredSubject) -> ui.SubjectStatus:
    """The state of ``row``. While no workflow gives it one, it shows the value of the
    ``status`` field of the record."""
    if field := row.record.status_field:
        return ui.SubjectStatus(row, default=spec.choice_label(row.read_value(field.name) or ""))
    return ui.SubjectStatus(row)


async def get_statuses_for_rows(
    app: type[App], model, rows: list, account: Account | None
) -> dict[int, SubjectStatus]:
    """Where the work on each of ``rows`` stands for ``account``, by the id of the row.
    A record that no workflow works on gives none."""
    if model.record.name not in app.manifest.subjects:
        return {}
    identities = {row.id: (app.name, model.subject_type, str(row.id)) for row in rows}
    statuses = await app.get_statuses_for_subjects(db_session(), list(identities.values()), account)
    return {row_id: statuses[identity] for row_id, identity in identities.items()}


async def get_listed_row_facts(
    app: type[App],
    model,
    rows: list,
    statuses: dict[int, SubjectStatus],
    account: Account | None,
) -> dict[int, tuple[str, ui.Link]]:
    """What each of ``rows`` says about a row that it lists, by the id of the row: the
    words, "Quote needs you" or "Quote failed", and the link to the listed row. Only
    a row with no work of its own in ``statuses``, or only a success, says it. It names the
    first listed row that ``account`` sees: a question for the caller, then a failure, each
    in the order of the lists. Only the rows that the row lists itself count, not the rows
    that these list."""
    ids = []
    for row in rows:
        status = statuses.get(row.id)
        if not status or not status.state or status.state == RunState.FINISHED:
            ids.append(row.id)
    lists = []
    subject_types = []
    for position, name in enumerate(app.manifest.list_listed_subjects(model.record)):
        listed = model.get_model(name)
        visible = listed.get_visible_rows(account)
        owner_id = visible.c[model.record.link_column]
        subject_types.append(listed.subject_type)
        lists.append(
            select(
                owner_id.label("owner_id"),
                literal(position).label("position"),
                literal(listed.subject_type).label("subject_type"),
                visible.c.id,
            ).where(owner_id.in_(ids))
        )
    if not ids or not lists:
        return {}

    listed_rows = union_all(*lists).subquery()
    listed_id = cast(listed_rows.c.id, Text)
    work = get_runs_needing_attention(app, subject_types, account)
    statement = (
        select(
            listed_rows.c.owner_id,
            listed_rows.c.subject_type,
            listed_id,
            work.c.needs_answer,
            work.c.state,
        )
        .join_from(
            listed_rows,
            work,
            (work.c.subject_type == listed_rows.c.subject_type) & (work.c.subject_id == listed_id),
        )
        .distinct(listed_rows.c.owner_id)
        .order_by(
            listed_rows.c.owner_id,
            case((work.c.needs_answer, 0), else_=1),
            listed_rows.c.position,
            listed_rows.c.id,
        )
    )
    first_rows = (await db_session().execute(statement)).all()
    identities = [(app.name, subject_type, row_id) for _, subject_type, row_id, _, _ in first_rows]
    named_rows = await get_rows_by_identity(app, identities, account)
    facts = {}
    for owner_id, subject_type, row_id, needs_answer, state in first_rows:
        named = named_rows[app.name, subject_type, row_id]
        title = named.get_title(ZoneInfo(Account.get_local_timezone(account)))
        reason = "failed" if state == RunState.FAILED else "was stopped"
        words = f"“{title}” needs you" if needs_answer else f"“{title}” {reason}"
        facts[owner_id] = (words, ui.Link(subject=named))
    return facts


async def get_description(
    template: str, record: spec.Record, values: dict, account: Account | None
) -> str:
    """Format direct substitutions. Expressions and filters still read stored values."""
    if not template:
        return ""
    zone = ZoneInfo(Account.get_local_timezone(account))
    shown = {}

    def substitute(match: re.Match) -> str:
        name = match[1]
        if name not in values:
            return match[0]
        cell = get_value_cell(record.fields_by_name[name], values[name], zone)
        shown[name] = get_cell_text(cell, zone)
        return "{{ shown." + name + " }}"

    template = re.sub(r"{{\s*record\.(\w+)\s*}}", substitute, template)
    return await get_rendered_text(template, record=values, shown=shown)


async def get_title_lines(
    app: type[App],
    model,
    rows: list,
    statuses: dict[int, SubjectStatus],
    values: dict,
    account: Account | None,
) -> dict[int, tuple[str, ui.Link | None]]:
    """The line under the title of each of ``rows``, by the id of the row, and what the line
    opens: what ``get_listed_row_facts`` gives for the row, or else its small line, which
    opens nothing."""
    facts = await get_listed_row_facts(app, model, rows, statuses, account)
    lines = {}
    for row in rows:
        line = await get_description(
            row.record.title_description, row.record, values[row.id], account
        )
        record = row.record
        if (
            not line
            and record.title_field
            and record.key_field
            and not row.read_value(record.title_field.name)
        ):
            line = f"{record.key_field.get_label()} {row.key_text()}"
        lines[row.id] = facts.get(row.id) or (line, None)
    return lines


async def get_list_title_cells(
    app: type[App], model, rows: list, account: Account | None
) -> dict[int, schemas.RowTitle]:
    """The cell that names each of ``rows`` as the list of its record shows the row, by
    the id of the row, for a place outside the table of that list."""
    counted = []
    if model.record.title_description:
        counted = model.record.counted_fields
    statuses = await get_statuses_for_rows(app, model, rows, account)
    values = await model.get_row_values(db_session(), rows, account, counted)
    lines = await get_title_lines(app, model, rows, statuses, values, account)
    return await get_title_cells(model, rows, statuses, lines, account)


async def get_title_cells(
    model,
    rows: list,
    statuses: dict[int, SubjectStatus],
    lines: dict[int, tuple[str, ui.Link | None]],
    account: Account | None,
) -> dict[int, schemas.RowTitle]:
    """The cell that names each of ``rows``, by the id of the row: its title, which opens
    its page, its picture, and its line in ``lines``, which ``get_title_lines`` gives.
    When the work on the row itself failed, the text of the failure in ``statuses`` takes
    the place of that line."""
    pictures = await model.get_pictures(db_session(), rows)
    cells = {}
    for row in rows:
        line, link = lines[row.id]
        status = statuses.get(row.id)
        if status and status.state in STOPPED_STATES and status.failure:
            line = status.failure
        cells[row.id] = schemas.RowTitle(
            row.get_title(ZoneInfo(Account.get_local_timezone(account))),
            link=get_title_link(row),
            image=pictures.get(row.id),
            description=line,
            description_link=link,
        )
    return cells


def get_title_link(row) -> ui.Link | None:
    """What the title of ``row`` opens: the page of the row when it has one. A row with no
    page can have the address of a site as its name, and its title then opens that site."""
    if row.has_page():
        return ui.Link(subject=row)
    if get_web_address(str(row)):
        return ui.Link(url=str(row))


def get_cells(
    row,
    names: list[str],
    lookups: dict,
    values: dict,
    zone: ZoneInfo,
    day: date | None = None,
) -> dict:
    """The cells of ``row`` for ``names``, by name. ``lookups`` is what ``get_lookups``
    gives for them, and ``values`` holds the number of each counted field. A title or key
    opens the page of its row when it has one. This also applies to the title or key of
    a linked row. ``get_value_cell`` writes a time in the reader’s timezone.
    A path through a list has no cell here: the table writes it."""
    record = row.record
    fields = record.fields_by_name
    cells = {}
    for name in names:
        if "." in name:
            continue
        if name == "status":
            cells[name] = get_row_status(row)
            continue
        field = fields[name]
        if field.key or field.title:
            cells[name] = ui.TextValue(row.get_title(zone), link=get_title_link(row))
        elif field.many and field.type in row.records:
            cells[name] = lookups[name][row.id]
        elif field.type in row.records:
            linked = lookups[name].get(row.read_value(name))
            if linked:
                cells[name] = ui.TextValue(linked.get_title(zone), link=get_title_link(linked))
            else:
                cells[name] = ui.TextValue("")
        elif field.type == "user":
            person = row.read_value(name)
            label = lookups[name].get(person, "Account removed") if person else ""
            cells[name] = ui.TextValue(label.partition("@")[0])
        elif field.type == "agent":
            held = row.read_value(name)
            agents = (held or []) if field.many else [held]
            cells[name] = ui.TextValue(
                ", ".join(lookups[name].get(slug, "Agent removed") for slug in agents if slug)
            )
        elif field.type == "approval":
            covered = {column: row.read_value(column) for column in [name, *field.covers]}
            cells[name] = get_value_cell(field, record.get_approval(field, covered), zone, day)
        elif field.type == "file":
            file = row.read_value(name)
            if not file:
                cells[name] = ui.TextValue("")
            elif file.id in lookups[name]:
                cells[name] = ui.TextValue(constants.FILE_GONE)
            else:
                cells[name] = ui.TextValue(file.name, link=ui.Link(url=file.url))
        elif field.is_counted:
            cells[name] = get_value_cell(field, values[name], zone, day)
        elif name in lookups:
            # The names of the accounts of a service.
            text = get_account_names(lookups[name], field, row.read_value(name))
            cells[name] = ui.TextValue(text)
        else:
            cells[name] = get_value_cell(field, row.read_value(name), zone, day)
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
    if ui_constants.ABSOLUTE_URL.match(text) and text.split() == [text]:
        try:
            return pydantic.AnyHttpUrl(text)
        except pydantic.ValidationError:
            # The text can have no host, such as "http://[".
            return


def get_value_cell(
    field: spec.Entry,
    value,
    zone: ZoneInfo,
    day: date | None = None,
) -> ui.Value:
    """A single field, or the words of each value of a list in the same order."""
    # ast-grep-ignore: rule-2 -- A stored zero and False both have words of their own.
    if value is None or value == "":
        if field.type == "approval":
            return ui.TextValue("Not yet")
        return ui.TextValue("")
    if field.many:
        single = field.model_copy(update={"many": False})
        decimals = field.type == "number" and any(n and not float(n).is_integer() for n in value)
        texts = [
            get_cell_text(get_value_cell(single, each, zone, day), zone, decimals=decimals)
            or "Not set"
            for each in value
        ]
        return ui.TextValue(", ".join(texts))
    if field.uses_choice_label:
        return ui.TextValue(spec.choice_label(value))
    match field.type:
        case "approval":
            approved_at = get_time_text(datetime.fromisoformat(value["at"]), zone, day, inline=True)
            return ui.TextValue(f"{value['by'].partition('@')[0]}, {approved_at}")
        case "boolean":
            return ui.TextValue("Yes" if value else "No")
        case "number":
            if re.search(r"(?:^|_)(year|number|no|id|code|zip|postcode)$", field.name):
                return ui.TextValue(
                    format(value, ".0f" if float(value).is_integer() else ".2f").replace("-", "−")
                )
            return ui.NumberValue(value)
        case "time":
            time = ui.TimeValue(value)
            if day:
                return ui.TextValue(get_time_text(time.when, zone, day))
            return time
        case "text" | None if get_web_address(value):
            return ui.TextValue(value, link=ui.Link(url=value))
    return ui.TextValue(str(value))


def discover(app: type[App]) -> list[ModuleType]:
    """Import the modules of the package of ``app``, as ``App.discover`` does, then
    declare a row page for each record in ``manifest.records_with_pages``.
    A page of the package that names the record as its ``subject`` replaces that page.
    The package declares its pages when Druks imports
    it, so Druks declares its own after. A second discover declares nothing.

    Declare Overview when the column has several entries or a person can start a
    workflow without a row. The home page of each other app is the one list or view of
    its column. Declare each app view and each record list. Give an add form its own
    page if it needs more than a dialog. Put the lists and views in column order. A list
    and the home page or tab that shows it take the same view and month parameters. Keep
    each page that the package declares at the same path and the navigation that
    the package gives the app."""
    modules = super(app, app).discover()
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    declared = app.page_routes.all()
    paths = get_pages_by_path(declared)
    claimed = {page.subject for page in declared if page.subject}
    records_with_pages = manifest.records_with_pages
    records = {record.name: record for record in manifest.records}
    views = {view.name: view for view in manifest.views}
    add_dialogs: dict[str, list[BodyEntry]] = {}

    def declare_page(path: str, name: str, label: str, read: PageFunction) -> PageRoute:
        if path in paths:
            return paths[path]
        read.__module__ = app.package
        read.__name__ = name
        return ui.page(path, label=label)(read)

    async def read_overview() -> ui.Page:
        return await get_overview_page(app)

    async def read_empty_home() -> ui.Page:
        return ui.Page(app.title, description=app.description)

    def make_view_page(view: spec.AppView) -> PageFunction:
        async def read_view() -> ui.Page:
            return await get_list_page(app, records[view.table.rows], view=view)

        return read_view

    def make_list_page(record: spec.Record, *, is_home: bool = False) -> PageFunction:
        """The page function of the list of ``record``. Its address takes one of the
        kinds of view of the record, and the month of a calendar."""
        kinds = tuple(view.kind for view in record.views) or ("table",)

        async def read_list(
            view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await get_list_page(
                app,
                record,
                add_entries=add_dialogs.get(record.name, ()),
                view_kind=view,
                month=month,
                is_home=is_home and not view and not month,
            )

        return read_list

    def declare_list(record: spec.Record) -> PageRoute:
        name = models.snake_name(record.name)
        title = f"Add {record.get_singular()}"
        entries = actions.list_add_entries(record, manifest, records)
        form_fields = {entry.name for entry in entries}
        previews = [
            {"service": field.type, "field": field.name, "inputs": field.preview}
            for field in record.fields
            if field.preview and field.name in form_fields
        ]

        async def read_add() -> ui.Page:
            link = get_list_link(app, record)
            return schemas.AddPage(
                title,
                parents=[link],
                controls=[ui.Link("Cancel", page=link.page)],
                blocks=await get_add_blocks(app, record, arguments={}, is_add_page=True),
                previews=previews,
            )

        listing = declare_page(
            f"/{name}", f"list:{name}", record.get_list_label(), make_list_page(record)
        )
        if record.name in manifest.subjects and not record.saves:
            # The drawing of each account needs the room of a page beside the form.
            if entries and not previews and all(entry.has_short_input for entry in entries):
                add_dialogs[record.name] = entries
            elif not holds_rows_in_a_row(entries):
                declare_page(f"/{name}/add", f"add:{name}", record.action_label("Add"), read_add)
        return listing

    def name_row_page(name: str, read: PageFunction) -> PageFunction:
        # A page is named for its function, and Druks finds its app by its module.
        read.__name__ = name
        read.__module__ = app.package
        return read

    def make_row_page(record: spec.Record) -> PageFunction:
        async def read_row(row_id: int) -> ui.Page:
            return await get_record_page(app, record, row_id)

        return read_row

    def make_list_tab(record: spec.Record, field: spec.Field) -> PageFunction:
        """The page function of the tab for ``field``. Its address takes what the address
        of the list of that record takes."""
        kinds = tuple(view.kind for view in records[field.type].views) or ("table",)

        async def read_tab(
            row_id: int, view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await get_list_tab(app, record, row_id, field, view_kind=view, month=month)

        return read_tab

    def make_activity_tab(record: spec.Record) -> PageFunction:
        async def read_activity(row_id: int) -> ui.Page:
            return await get_activity_tab(app, record, row_id)

        return read_activity

    navigation = []

    if manifest.has_overview:
        overview = declare_page("/", "app:overview", "Overview", read_overview)
        navigation.append(overview.name)
    elif manifest.navigation_names:
        # The home page of an app with one list is that list. The switch and the
        # month controls change its address, so it takes the same parameters.
        [name] = manifest.navigation_names
        if name in records:
            app._get_home_page = staticmethod(make_list_page(records[name], is_home=True))
        else:
            app._get_home_page = staticmethod(make_view_page(views[name]))
    else:
        app._get_home_page = staticmethod(read_empty_home)
    pages = {name: declare_list(records[name]) for name in manifest.navigation_record_names}
    for name, view in views.items():
        pages[name] = declare_page(
            f"/{name}", f"view:{name}", view.get_label(), make_view_page(view)
        )
    navigation.extend(pages[name].name for name in manifest.navigation_names)
    if "navigation" not in vars(app):
        app.navigation = navigation

    for record in manifest.records:
        model = getattr(module, record.name)
        if record.name not in records_with_pages or model in claimed:
            continue
        name = model.subject_type
        row_page = ui.page(f"/{name}/{{row_id}}", label="Overview", subject=model)(
            name_row_page(name, make_row_page(record))
        )
        for field in record.fields:
            if field.many and field.type in records:
                row_page.child(f"/{field.name}", label=field.get_label())(
                    name_row_page(f"{name}.{field.name}", make_list_tab(record, field))
                )
        if manifest.has_activity(record):
            activity_path = "activity"
            if any(child.path == "/activity" for child in row_page.children):
                activity_path = "row-activity"
            row_page.child(f"/{activity_path}", label="Activity")(
                name_row_page(f"{name}.{activity_path}", make_activity_tab(record))
            )
    return modules


async def list_parent_links(app: type[App], row: models.StoredSubject) -> list[ui.Link]:
    """Follow the row that lists ``row`` in a ``many`` field, then its owner, while
    each has a page. Stop at the first record with a list page. The first link
    opens that list. Each next link opens an owner row, outermost first."""
    if row.record.name in app.manifest.navigation_record_names:
        return [get_list_link(app, row.record)]
    owner = await row.get_owner()
    if owner and owner.has_page():
        parents = await list_parent_links(app, owner)
        return [*parents, ui.Link(str(owner), subject=owner)]
    return []


async def list_subject_fields(runs: Sequence[Row], account: Account) -> list[dict]:
    """What an item of the Inbox shows of the row of each of ``runs``: its title, its
    identity and the links to its parents. A row of an App file can change or disappear, or
    be one that ``account`` cannot see. Such a row gives no title and no identity, so the
    item opens the run."""
    rows = {
        app.name: await get_rows_by_identity(app, identities, account)
        for app, identities in list_identities(runs).items()
    }
    fields = []
    for run in runs:
        subject = {
            "title": None,
            "subject_app": None,
            "subject_type": None,
            "subject_id": None,
            "parents": [],
        }
        shown = {
            "subject_app": run.subject_app,
            "subject_type": run.subject_type,
            "subject_id": run.subject_id,
        }
        identity = (run.subject_app, run.subject_type, run.subject_id)
        app = registry.get_workflow(run.kind).app
        if run.subject_id and app not in rows:
            subject |= {**shown, "title": run.subject_key}
        elif run.subject_id and identity in rows[app]:
            row = rows[app][identity]
            parents = await list_parent_links(registry.get_app(app), row)
            subject |= {**shown, "title": row.key, "parents": parents}
        fields.append(subject)
    return fields


def get_missing_row_page(app: type[App], record: spec.Record) -> ui.Page:
    controls = []
    if record.name in app.manifest.navigation_record_names:
        link = get_list_link(app, record)
        controls.append(ui.Link(f"Go to {record.get_plural()}", page=link.page))
    return ui.Page(
        f"This {record.get_singular()} is not here",
        blocks=[
            ui.EmptyState(
                "It may have been removed, or you may not have access to it.", controls=controls
            )
        ],
    )


async def get_row_and_head(
    app: type[App], record: spec.Record, row_id: int, account: Account | None
) -> tuple[models.StoredSubject, SubjectStatus | None, dict, dict]:
    """The row ``row_id`` of ``record`` for ``account``, where the work on it stands, the
    values that a template reads, and the head that each page of the row shows: the path,
    the line under the title that ``get_title_lines`` gives, and the count of visible rows
    in each list. When a workflow works on the record, the head shows the status of the
    row. A row with a sign-in of another person is a row that does not exist."""
    manifest = app.manifest
    model = getattr(sys.modules[f"{app.package}.manifest"], record.name)
    session = db_session()
    row = await session.scalar(
        select(model).where(model.id == row_id, model.is_visible_to(account))
    )
    if not row:
        raise ObjectNotFound(record.get_label(), {"id": row_id})
    counts = {}
    for field in record.fields:
        if field.many and field.type in model.records:
            visible = model.get_model(field.type).get_visible_rows(account, row)
            count = select(func.count()).select_from(visible)
            counts[f"{model.subject_type}.{field.name}"] = count.scalar_subquery()
    tab_counts = {}
    if counts:
        totals = (await session.execute(select(*counts.values()))).one()
        tab_counts = dict(zip(counts, totals, strict=True))
    status = None
    if record.name in manifest.subjects:
        status = get_row_status(row)
    statuses = await get_statuses_for_rows(app, model, [row], account)
    values = await model.get_row_values(session, [row], account, record.counted_fields)
    lines = await get_title_lines(app, model, [row], statuses, values, account)
    description, description_link = lines[row.id]
    head = {
        "title": row.get_title(ZoneInfo(Account.get_local_timezone(account))),
        "description": description,
        "description_link": description_link,
        "parents": await list_parent_links(app, row),
        "status": status,
        "tab_counts": tab_counts,
        # The line under the title can name a listed row, and a number can count the rows
        # of another record. The page follows only its own row.
        "is_refreshed_with_dock": bool(
            manifest.list_listed_subjects(record) or record.counted_fields
        ),
    }
    return row, statuses.get(row.id), values[row.id], head


async def get_activity_tab(app: type[App], record: spec.Record, row_id: int) -> ui.Page:
    """The activity of the row ``row_id`` of ``record``."""
    account = await Account.get_current(db_session())
    try:
        row, _, _, head = await get_row_and_head(app, record, row_id, account)
    except ObjectNotFound:
        return get_missing_row_page(app, record)
    return schemas.RecordPage(**head, blocks=[ui.Card(blocks=[ui.SubjectActivity(row)])])


async def get_list_tab(
    app: type[App],
    record: spec.Record,
    row_id: int,
    list_field: spec.Field,
    *,
    view_kind: str | None = None,
    month: date | None = None,
) -> ui.Page:
    """The rows that the row ``row_id`` of ``record`` lists in ``list_field``, with the
    views of the listed record. The address of the tab selects the ``view_kind`` and the
    calendar ``month``."""
    account = await Account.get_current(db_session())
    try:
        row, _, _, head = await get_row_and_head(app, record, row_id, account)
    except ObjectNotFound:
        return get_missing_row_page(app, record)
    listed = row.get_model(list_field.type)
    shown = listed.record.get_view(view_kind)
    filters = []
    if switch := get_view_switch(listed.record, shown):
        filters.append(switch)
    section, is_refreshed_with_dock = await get_list_section(
        app, listed, shown, account, month=month, owner=row
    )
    if is_refreshed_with_dock:
        head["is_refreshed_with_dock"] = True
    return schemas.RecordPage(
        **head,
        filters=filters,
        blocks=[section],
        list_plural=listed.record.get_plural() if shown.table else "",
    )


async def get_record_page(app: type[App], record: spec.Record, row_id: int) -> ui.Page:
    """Overview of the row ``row_id`` of ``record``, for the caller.

    It shows the open question or failure first, then a card for each markdown
    and each file, and the fields of the row in Details at their side. A file shows as
    ``get_file_block`` says, or as ``constants.FILE_GONE``. The header offers the starts
    from ``list_start_actions``, and "Open on" with the site of the ``url`` of the record
    when it gives one web address. A record with ``metrics`` shows them above all of it.
    Details does not say again what the top of the page shows: a field of ``metrics`` and
    the ``status`` field. No part of it shows a hidden field, unless ``metrics`` names it.

    A row with editable fields shows them in one in-place form, which is Details and
    the card of each editable markdown and file. A field that nobody edits is a fact of
    that form, in its place. The shell offers Edit, and shows the question or failure
    first in both states. Only a record with a workflow has Remove. It is a button of
    the form, or of the header when the row has no editable fields. A record with an
    Activity tab also shows the last three lines of it, in "What happened" under the
    question or failure, while Druks works on the row or after the work stopped."""
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    account = await Account.get_current(db_session())
    try:
        row, work, values, head = await get_row_and_head(app, record, row_id, account)
    except ObjectNotFound:
        return get_missing_row_page(app, record)
    records = row.records
    entries = actions.list_edit_entries(record, records)
    arguments = {"row_id": str(row.id)}
    services = registry.service_registry.list_sign_in_services()
    form_starts = list_form_starts(manifest.list_start_workflows(record), records)
    starts = await list_start_actions(module, form_starts, records, services, row)
    start_entries = [entry for _, start_inputs in form_starts for entry in start_inputs]
    links = list_sign_in_links(app, [*start_entries, *entries], services)
    controls = []
    if len(starts) > 1:
        controls.append(ui.Menu("Start a task", starts))
    else:
        controls.extend(starts)
    removes = []
    if work:
        warnings = [f"Remove {head['title']}?"]
        lists = [
            (records[field.type], count)
            for field in record.fields
            if field.many and field.type in records
            if (count := head["tab_counts"][f"{row.subject_type}.{field.name}"])
        ]
        if lists:
            counts = " and ".join(listed.get_count(count) for listed, count in lists)
            verb = "is" if sum(count for _, count in lists) == 1 else "are"
            warnings.append(f"Its {counts} {verb} removed too.")
        if work.label and work.state in (RunState.PARKED, RunState.SCHEDULED, RunState.RUNNING):
            warnings.append(f"“{work.label}” stops.")
        warnings.append("You cannot undo this.")
        if manifest.has_overview and record.name in manifest.navigation_record_names:
            destination = get_list_link(app, record)
        else:
            destination = ui.Link(url=f"/{app.name}")
        removes.append(
            ui.Action(
                label=record.action_label("Remove"),
                operation=actions.get_record_operation("remove", record),
                arguments=arguments,
                tone="danger",
                confirm=" ".join(warnings),
                link=destination,
            )
        )
    if not entries:
        controls.extend(removes)
    zone = ZoneInfo(Account.get_local_timezone(account))
    source = row.title_source()
    header = {source.name} if source else set()
    if record.key_field and record.title_field:
        header.add(record.key_field.name)
    if (
        head["description"]
        and not head["description_link"]
        and (match := re.fullmatch(r"\s*{{\s*record\.(\w+)\s*}}\s*", record.title_description))
        and head["description"] == str(values.get(match[1], ""))
    ):
        header.add(match[1])
    if record.url:
        text = await get_rendered_text(record.url, record=values)
        if address := get_web_address(text):
            site = address.host.removeprefix("www.")
            label = f"Open on {site}"
            if match := re.fullmatch(r"\s*{{\s*record\.(\w+)\s*}}\s*", record.url):
                header.add(match[1])
                label = text.removeprefix("https://").removeprefix("www.")
            controls.append(ui.Link(label, url=text))
    edited = [entry.name for entry in entries]
    metric_names = [entry.field for entry in record.metrics]
    shown = [
        field.name
        for field in record.fields
        if field.type not in ("markdown", "file")
        and not (field.many and field.type in records)
        and field.name not in header
        and not field.is_status
        and not field.is_hidden
        and field.name not in [*metric_names, *edited]
    ]
    files = [field.name for field in record.fields if field.type == "file"]
    lookups = await get_lookups(
        type(row),
        list(dict.fromkeys([*shown, *metric_names, *files, *edited])),
        [row],
        account,
    )
    link_names = [name for name in shown if record.fields_by_name[name].type in records]
    names = [name for name in shown if name not in link_names]
    cells = get_cells(row, names, lookups, values, zone)
    for name in link_names:
        linked = lookups[name].get(row.read_value(name))
        cells[name] = await get_linked_row_cell(linked, account)
    fields = await list_edit_fields(module, entries, records, services, lookups, row)
    inputs = dict(zip(edited, fields, strict=True))
    read_values = {name: None for name in edited if name in header}
    for name in edited:
        field = record.fields_by_name[name]
        if name in header or field.type in ("file", "markdown"):
            continue
        if (
            field.many
            or field.type in ("boolean", "user", "agent", "number")
            or name in lookups
            and field.type not in records
        ):
            read_values.update(get_cells(row, [name], lookups, values, zone))
    details = []
    cards = []
    for field in record.fields:
        if field.name in inputs:
            details.append(inputs[field.name])
        elif field.name in shown:
            details.append(ui.Fact(field.get_label(record.name), cells[field.name]))
        if field.is_hidden or field.type not in ("markdown", "file"):
            continue
        value = row.read_value(field.name)
        if not value:
            continue
        if field.type == "file" and value.id in lookups[field.name]:
            content = ui.Text(constants.FILE_GONE)
        elif field.name in inputs:
            # The form shows this text or file in a card of its own.
            continue
        elif field.type == "markdown":
            content = ui.Markdown("\n\n".join(filter(None, value)) if field.many else value)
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
                    label="Save changes",
                    operation=actions.get_record_operation("edit", record),
                    arguments=arguments,
                    tone="primary",
                ),
                extra_actions=removes,
            )
        )
    main.extend(cards)

    question_links = []
    if work:
        if work.gate:
            attention = await list_rows_needing_attention(app, account)
            questions = [subject for subject, needs_answer, *_ in attention if needs_answer]
            # The question can be for another person.
            if row in questions:
                question_links = [ui.Link(subject=each) for each in questions]
        is_working_or_stopped = work.state in (
            *STOPPED_STATES,
            RunState.SCHEDULED,
            RunState.RUNNING,
        )
        if is_working_or_stopped and manifest.has_activity(record):
            main.insert(
                0, ui.Card(title="What happened", blocks=[ui.SubjectActivity(row, limit=3)])
            )
    question = [ui.GateControls(row)] if work else []
    blocks = [*question, *main]
    if details and not inputs:
        side = ui.Card(title="Details", blocks=[ui.Facts(details)])
        if main:
            blocks = [ui.Columns([ui.Stack(blocks), side], layout="sidebar")]
        else:
            blocks = [*question, side]
    blocks = [ui.Section(name="row", blocks=blocks), *links]
    if record.metrics:
        numbers = get_cells(row, metric_names, lookups, values, zone)
        blocks.insert(0, await get_metrics(record, numbers, record=values))
    fallback = (
        not record.naming_field
        or record.title_field
        and not row.read_value(record.title_field.name)
    )
    return schemas.RecordPage(
        **head,
        question_links=question_links,
        blocks=blocks,
        controls=controls,
        read_values=read_values,
        edit_title=record.get_singular() if fallback else "",
    )


async def get_linked_row_cell(row, account: Account | None) -> ui.TextValue:
    """The cell of a link to ``row`` in Details: its title, and under the title of a row
    with a page the small line of that row. With no row, the cell is empty."""
    if not row:
        return ui.TextValue("")
    description = ""
    if row.has_page() and row.record.title_description:
        counted = row.record.counted_fields
        values = await row.get_row_values(db_session(), [row], account, counted)
        description = await get_description(
            row.record.title_description, row.record, values[row.id], account
        )
    return ui.TextValue(
        row.get_title(ZoneInfo(Account.get_local_timezone(account))),
        link=get_title_link(row),
        description=description,
    )


async def list_edit_fields(
    module, entries: list[BodyEntry], records: dict, services: dict, lookups: dict, row
) -> list[ui.Field]:
    """The fields of the edit, one for each value that the edit takes, as
    ``get_form_field`` says. Each starts with the value of the row. A link starts with the key
    of the linked row and a user with the username. The edit gets both from
    ``lookups`` by id. A sign-in starts with the name of the row. An upload holds
    the file of the row, unless someone deleted the file. The option of a linked row links to the
    page of that row, when it has one."""
    fields = []
    for entry in entries:
        value = row.read_value(entry.name)
        link = None
        if entry.declaration.type in services:
            # The column holds the id of the sign-in, and the body takes its name.
            value = row.key
        elif entry.declaration.type in records:
            linked = lookups[entry.name].get(value)
            value = ""
            if linked:
                value = str(linked.read_value(linked.record.key_field.name))
                link = get_title_link(linked)
        elif entry.declaration.type == "user":
            value = lookups[entry.name].get(value, "")
        elif entry.declaration.type != "file":
            value = pydantic_core.to_jsonable_python(value)
        elif value and value.id in lookups[entry.name]:
            value = None
        starting = dataclasses.replace(entry, default=value)
        fields.append(await get_form_field(module, starting, records, services, link))
    return fields


async def list_start_actions(
    module,
    form_starts: list[tuple[spec.AppWorkflow, list[BodyEntry]]],
    records: dict,
    services: dict,
    row=None,
) -> list[ui.Action]:
    """One action for each workflow of ``form_starts``, which ``list_form_starts``
    gives, to start it on ``row``. A workflow with no record starts on no row.
    Each action shows the label of the workflow or its name in words. Only a
    single workflow with no label gets "Start" before its name.
    Each input has a field, as ``get_form_field`` says. An input named like a
    field takes the value of the row when the form leaves it empty. ``services`` gives
    each sign-in service by its slug."""
    field_names = set()
    arguments = {}
    if row:
        field_names = {field.name for field in row.record.fields}
        arguments = {"row_id": str(row.id)}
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
        # The first start is the main button of the header.
        tone = "default"
        if not starts:
            tone = "primary"
        starts.append(
            ui.Action(
                label=label,
                operation=actions.get_start_operation(workflow),
                arguments=arguments,
                fields=fields,
                tone=tone,
            )
        )
    return starts
