"""The pages that Druks makes for an App file."""

import dataclasses
import re
import sys
from calendar import monthrange
from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import ModuleType
from typing import Literal
from zoneinfo import ZoneInfo

import pydantic
import pydantic_core
from sqlalchemy import (
    CTE,
    Numeric,
    Row,
    Select,
    Subquery,
    Text,
    and_,
    case,
    cast,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import aliased, selectinload, undefer
from sqlalchemy.sql import ColumnElement

from druks import models, registry, ui
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.apps import App
from druks.db import db_session
from druks.durable.enums import ACTIVE_STATES, STOPPED_STATES, RunState
from druks.durable.models import AgentCall, Run
from druks.durable.schemas import SubjectStatus
from druks.events.models import Event
from druks.exceptions import ObjectNotFound
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord
from druks.settings import get_settings
from druks.ui import constants as ui_constants
from druks.ui.blocks import get_status_word
from druks.ui.page import PageFunction, PageRoute

from . import actions, constants, python_types, schemas, spec, workflow_pages
from .datastructures import BodyEntry
from .models import get_rendered_text, get_time_text


async def get_overview_page(app: type[App]) -> ui.Page:
    """Activity and the first useful action for this reader of an App file."""
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    session = db_session()
    account = await Account.get_current(session)
    records = {record.name: record for record in manifest.records}
    workflows = manifest.overview_workflows
    services = registry.service_registry.list_sign_in_services()
    form_starts = list_form_starts(workflows, records)
    forms = {}
    starts = await list_start_actions(module, form_starts, records, services, forms)
    disabled = {}
    links, notices = await connection_blocks(app, account, None, form_starts, disabled)
    add = None
    views = {view.name: view.table.rows for view in manifest.views}
    for path in manifest.navigation_names:
        name = views.get(path, path)
        if add := await get_add_control(app, getattr(module, name), forms):
            break
    questions, failures, recent, busy = await get_overview_rows(app, account)
    main = []
    side = []
    about = ui.Section(title="About this app", blocks=[ui.Text(app.description or "")])
    description = app.description or ""
    if len(description) > 200:
        description = ""
        side.append(about)
    if questions:
        questions[0].primary = len(questions) == 1
        main.append(
            ui.Section(title="Needs you", count=len(questions), blocks=[ui.List(questions)])
        )
    elif not failures or not manifest.has_overview:
        main.append(ui.Section(title="Needs you", blocks=[ui.Text("Nothing needs you.")]))
    coming = []
    if not manifest.has_overview:
        if not manifest.workflows:
            main = []
        main.extend(await list_workflows(app, account, bool(questions)))
    else:
        if failures:
            stopped = any(item.state.label == ui_constants.STOPPED for item in failures)
            main.append(
                ui.Section(
                    title="Failed or stopped" if stopped else "Failed",
                    count=len(failures),
                    blocks=[ui.List(failures)],
                )
            )
        if recent:
            main.append(recent)
        coming = await list_calendar_sections(app, account)
        main.extend(coming)
        if not coming and not recent:
            main.extend(await latest_sections(app, account))
    primary = None
    if len(questions) != 1:
        primary = add
        if not questions:
            primary = next(
                (
                    start
                    for start in starts
                    if start.operation not in busy and start.operation not in disabled
                ),
                add,
            )
    empty = (
        manifest.has_overview and len(main) == 1 and not (questions or failures or recent or coming)
    )
    if empty:
        kinds = [workflow.kind for workflow in app.workflows.all()]
        empty = not await session.scalar(
            select(Run.id).where(Run.kind.in_(kinds), Run.is_visible_to(account)).limit(1)
        )
        for record in manifest.records:
            if not empty:
                break
            model = getattr(module, record.name)
            empty = not await session.scalar(select(model.get_visible_rows(account).c.id).limit(1))
    metrics = await get_app_metrics(app, account, empty=empty)
    if empty:
        text = "Questions for you, failures and recent work show here."
        first = add or primary
        if add:
            text += f" Add the first {records[name].get_singular()} to start."
            add = None
        elif first:
            text += f" Start “{first.label}” to begin."
            starts.remove(first)
        if first:
            first.tone = "primary"
        primary = None
        main = [
            ui.EmptyState("Nothing here yet", description=text, controls=[first] if first else [])
        ]
        if metrics:
            main.append(metrics)
        if app.description:
            description = ""
            main.append(about)
        side = []
    elif metrics:
        metrics.title = "At a glance"
        side.insert(0, metrics)
    for workflow in workflows:
        if holds_rows_in_a_row(actions.list_start_entries(workflow, records), records):
            label = workflow.get_label()
            main.extend(
                [
                    ui.Text(f"“{label}” is started from Chat: a form cannot hold its inputs."),
                    ui.Link("Open Chat", url="/chat"),
                ]
            )
    main[:0] = notices
    main.extend(links)
    if notices and not (primary or add or empty or len(questions) == 1) and notices[0].controls:
        notices[0].controls[0].tone = "primary"
    blocks = (
        [ui.Columns([ui.Stack(main, gap="large"), ui.Stack(side, gap="large")], layout="sidebar")]
        if side
        else main
    )
    return schemas.ListPage(
        app.title,
        description=description,
        overview=True,
        forms=forms,
        disabled_starts=disabled,
        question_count=len(questions),
        controls=header_controls(starts, add=add, primary=primary),
        blocks=blocks,
        is_refreshed_with_dock=True,
    )


async def list_workflows(app, account, waiting: bool) -> list[ui.Block]:
    """The home of an app whose work starts elsewhere."""
    inbox = ui.Link("Open Inbox", url="/")
    items = []
    asks = False
    session = db_session()
    for workflow in app.workflows.all():
        declaration = workflow.manifest
        triggers = declaration.runs
        asks |= any(step.ask for step in declaration.steps)
        last = await Run.list_recent(session, [workflow.kind], account, 1)
        item = schemas.WorkItem(workflow.get_label(), meta="Not run yet")
        if last:
            run = last[0]
            item.meta = ""
            item.link = ui.Link(url=f"/runs/{run.id}")
            item.asked_at = run.created_at
            item.state = run_word(run)
            item.detail = run.failure or ""
            if await Run.list_retryable_ids(session, [run], account):
                item.retry = run.id
        if schedule := await workflow.get_schedule(session):
            item.schedule = schedule
            item.zone = get_settings().timezone
            if await workflow.has_enabled_schedule(session):
                item.next_at = next(iter(workflow_pages.list_next_runs(schedule, 1)), None)
            else:
                item.meta = "Paused"
        reasons = [
            f"When {spec.make_label(event.replace('.', '_'))}" for event in triggers.on_event
        ]
        if triggers.on_record_add:
            record = workflow.records[declaration.record]
            reasons.append(f"When a {record.get_singular()} is added")
        for change in triggers.on_record_change:
            name, _, field = change.partition(".")
            record = workflow.records[name]
            label = record.fields_by_name[field].get_label(name) if field else record.get_label()
            reasons.append(f"When {label} changes")
        for name in triggers.on_workflow_finished:
            named = next((w for w in app.manifest.workflows if w.name == name), None)
            label = named.get_label() if named else spec.make_label(name)
            reasons.append(f"When “{label}” finishes")
        item.description = " · ".join(reasons)
        items.append(item)
    if not items:
        return [
            ui.EmptyState(
                "Nothing to do here",
                description="This app has nothing to show yet.",
                controls=[inbox],
            )
        ]
    blocks = [ui.Section(title="What this app does", blocks=[ui.List(items)])]
    if asks and not waiting:
        blocks.extend(
            [ui.Text("When it has a question for you, it shows here and in the Inbox."), inbox]
        )
    return blocks


async def get_app_metrics(
    app: type[App], account: Account | None, *, empty: bool = False
) -> ui.Metrics | None:
    """The ``metrics`` on Overview, each record list and each app view.
    They count the rows that ``account`` sees, each field of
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
        result = await get_metrics(manifest, cells, app=values)
        if empty:
            result.metrics = [
                metric
                for metric, entry in zip(result.metrics, manifest.metrics, strict=True)
                if values[entry.field]
            ]
        return result if result.metrics else None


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
        description = (
            await get_description(
                entry.description,
                holder,
                context["record"],
                await Account.get_current(db_session()),
            )
            if "record" in context
            else await get_rendered_text(entry.description, **context)
        )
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


def run_word(run: Run, approved: bool | None = None) -> ui.StatusValue:
    word, tone = constants.RECENT_STATES[run.state]
    # ast-grep-ignore: rule-2 -- False records a rejection. None means no answer.
    if run.input_gate or approved is not None:
        ask = run.input_request or {}
        word = get_status_word(
            run.input_gate,
            run.state,
            is_approval=bool(ask.get("approves")),
            waiting_for=ask.get("approver"),
            approved=approved,
        )
        if approved is False:
            tone = "neutral"
    return ui.StatusValue(word, tone=tone)


async def get_overview_rows(app, account):
    """Use the same visible subjects as the dock. A run without a row page opens on
    its own page, including a question started without a subject."""
    session = db_session()
    zone = ZoneInfo(Account.get_local_timezone(account))
    kinds = [workflow.kind for workflow in app.workflows.all()]
    attention = await list_rows_needing_attention(app, account)
    subjects = {run_id: row for row, _, _, run_id, *_ in attention}
    subject_types = [model.subject_type for model in get_records_by_model(app)]
    open_work = (
        Run.get_open_subjects(
            workflows=kinds, states=(RunState.PARKED,), include_subjectless=True, account=account
        )
        .order_by(None)
        .subquery()
    )
    waiting = select(open_work.c.run_id).where(
        open_work.c.needs_answer, ~has_row_page(open_work, app, subject_types)
    )
    statement = (
        select(Run)
        .options(undefer(Run.subject_id), selectinload(Run.agent_calls))
        .where(
            Run.id.in_(subjects.keys())
            | Run.id.in_(waiting)
            | (
                Run.subject_id.is_(None)
                & Run.kind.in_(kinds)
                & Run.is_visible_to(account)
                & Run.state.in_([RunState.FAILED, RunState.ORPHANED])
            )
        )
    )
    runs = list(await session.scalars(statement))
    retryable = await Run.list_retryable_ids(session, runs, account)
    busy = {actions.get_start_operation(app.workflows.get(run.kind).manifest) for run in runs}
    recent = None
    if app.manifest.has_overview:
        included = [
            workflow.kind
            for workflow in app.workflows.all()
            if not workflow.manifest.runs.on_record_add
        ]
        # A workflow can run both on add and on demand. Only the latter
        # records a person on the start event.
        recent_kind = Run.kind.in_(included)
        if len(included) < len(kinds):
            manual = select(Event.payload["run"].astext).where(
                Event.app == app.name,
                Event.type.in_(("workflow.scheduled", "workflow.retried")),
                Event.payload["person"].astext.is_not(None),
            )
            recent_kind |= Run.kind.in_(kinds) & Run.id.in_(manual)
        visible_subjects = [
            (Run.subject_app == app.name)
            & (Run.subject_type == model.subject_type)
            & Run.subject_id.in_(select(cast(model.get_visible_rows(account).c.id, Text)))
            for model in get_records_by_model(app)
        ]
        query = (
            select(Run, func.count().over())
            .options(
                undefer(Run.subject_app),
                undefer(Run.subject_id),
                undefer(Run.subject_type),
                selectinload(Run.agent_calls),
            )
            .where(
                recent_kind,
                or_(
                    Run.subject_id.is_(None),
                    Run.subject_app != app.name,
                    ~Run.subject_type.in_(subject_types),
                    *visible_subjects,
                ),
                Run.is_visible_to(account),
                Run.id.not_in([run.id for run in runs]),
            )
            .order_by(Run.created_at.desc(), Run.id.desc())
            .limit(constants.RECENT_RUNS)
        )
        results = (await session.execute(query)).all()
        latest = [run for run, _ in results]
        identities = [
            (run.subject_app, run.subject_type, run.subject_id) for run in latest if run.subject_id
        ]
        visible = await get_rows_by_identity(app, identities, account)
        for run in latest:
            if row := visible.get((run.subject_app, run.subject_type, run.subject_id)):
                subjects[run.id] = row
            if run.state in (RunState.RUNNING, RunState.SCHEDULED, RunState.PARKED):
                busy.add(actions.get_start_operation(app.workflows.get(run.kind).manifest))
    else:
        latest = []
    grouped = defaultdict(list)
    for row in subjects.values():
        grouped[type(row)].append(row)
    cells = {
        model: await get_list_title_cells(app, model, rows, account)
        for model, rows in grouped.items()
    }
    lines = await run_lines(app, [run for run in runs + latest if not run.subject_id], zone)

    def item(run):
        row = subjects.get(run.id)
        title = cells[type(row)][row.id] if row else None
        return schemas.WorkItem(
            title.text if title else run.subject_key or run.label,
            link=title.link if title else ui.Link(url=f"/runs/{run.id}"),
            image=title.image if title else None,
            meta=f"“{run.label}”" if row or run.subject_key else lines.get(run.id, ""),
            asked_at=run.created_at,
            state=run_word(run),
            detail=(run.failure_message or "").partition("\n\n")[0],
        )

    questions = []
    failures = []
    parked = [run for run in runs if run.state == RunState.PARKED]
    for run in sorted(parked, key=lambda run: (run.input_requested_at, run.id)):
        row = subjects.get(run.id)
        question = question_item(
            run, row, cells[type(row)][row.id].image if row else None, zone, short=len(parked) <= 3
        )
        question.meta = question.meta or lines.get(run.id, "")
        questions.append(question)
    for run in sorted(runs, key=lambda run: run.updated_at, reverse=True):
        if run.state in STOPPED_STATES:
            failure = item(run)
            failure.asked_at = run.updated_at
            failure.button = "Open"
            failure.retry = run.id if run.id in retryable else ""
            failures.append(failure)
    if latest:
        approvals = await Run.approval_answers(session, latest)
        items = []
        outputs = {}
        for kind in {run.kind for run in latest}:
            declaration = app.workflows.get(kind).manifest
            outputs.update(
                await workflow_pages.list_results(
                    declaration,
                    [run for run in latest if run.kind == kind],
                    app.manifest.instructions,
                )
            )
        for run in latest:
            entry = item(run)
            entry.state = run_word(run, approvals.get(run.id))
            if not entry.detail and run.id in outputs:
                entry.detail = re.split(r"(?<=[.!?])\s+", outputs[run.id], maxsplit=1)[0]
            items.append(entry)
        total = results[0][1]
        recent = ui.Section(
            name="recent",
            title="Recent activity",
            count=total if total > len(items) else None,
            controls=[ui.Link("Open Activity", url="/events")] if total > len(items) else [],
            blocks=[ui.List(items)],
        )
    return questions, failures, recent, busy


async def run_lines(app, runs, zone):
    """Only plain inputs can name a run. In particular a sign-in contains a vault id."""
    fields = {
        run.id: [
            entry
            for entry in app.workflows.get(run.kind).manifest.inputs
            if entry.type in ("text", "number", "boolean", "time") and not entry.many
        ]
        for run in runs
    }
    given = await Run.list_inputs([key for key, entries in fields.items() if entries])
    lines = {}
    for key, values in given.items():
        parts = []
        for field in fields[key]:
            if field.name in values and values[field.name] not in ("", None):
                value = get_cell_text(get_value_cell(field, values[field.name], zone), zone)
                part = f"{field.get_label()}: {value}"
                if len(part) <= 60 and "\n" not in part:
                    parts.append(part)
        lines[key] = " · ".join(parts[:2])
    return lines


async def latest_sections(app, account):
    sections = []
    module = sys.modules[f"{app.package}.manifest"]
    for name in app.manifest.navigation_record_names:
        model = getattr(module, name)
        statement = (
            select(model)
            .where(model.is_visible_to(account))
            .order_by(model.updated_at.desc(), model.id.desc())
            .limit(5)
        )
        rows = list(await db_session().scalars(statement))
        if not rows:
            continue
        cells = await get_list_title_cells(app, model, rows, account)
        items = [
            schemas.WorkItem(
                cells[row.id].text,
                link=cells[row.id].link,
                image=cells[row.id].image,
                meta=get_row_status(row).default,
                asked_at=row.updated_at,
                detail=cells[row.id].description,
            )
            for row in rows
        ]
        link = get_list_link(app, model.record)
        sections.append(
            ui.Section(
                title=f"Latest {model.record.get_plural()}",
                controls=[ui.Link("Show all", page=link.page)],
                blocks=[ui.List(items)],
            )
        )
        if len(sections) == 2:
            break
    return sections


async def list_calendar_sections(app: type[App], account: Account | None) -> list[ui.Section]:
    """The next five visible times on each calendar in navigation order.
    A row with two upcoming times appears twice."""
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
        events = model.select_calendar_rows(account, calendar)
        statement = (
            events.where(events.selected_columns.moment >= now)
            .add_columns(func.count().over())
            .limit(5)
        )
        entries = (await session.execute(statement)).all()
        if not entries:
            continue
        rows = {row.id: row for row, _, _, _ in entries}
        cells = await get_list_title_cells(app, model, list(rows.values()), account)
        first, dot, last = calendar.time.partition(".")
        field = record.fields_by_name[first]
        if dot:
            field = model.records[field.type].fields_by_name[last]
        items = []
        total = entries[0][3]
        for row, moment, listed, _ in entries:
            cell = cells[row.id]
            label = f"{field.get_label(record.name)} {get_time_text(moment, now.tzinfo)}"
            items.append(
                schemas.WorkItem(
                    cell.text,
                    link=cell.link,
                    image=cell.image,
                    meta=" · ".join(
                        filter(
                            None,
                            [
                                label,
                                listed.get_title(now.tzinfo) if listed else "",
                                cell.description,
                            ],
                        )
                    ),
                    detail=get_row_status(row).default,
                )
            )
        link = get_list_link(app, record)
        sections.append(
            ui.Section(
                name=f"next_{models.snake_name(record.name)}",
                title=f"{record.get_list_label()} coming up",
                controls=[ui.Link("Open calendar", page=link.page, arguments={"view": "calendar"})],
                count=total if total > len(items) else None,
                blocks=[ui.List(items)],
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


async def get_add_control(
    app, model, forms, *, owner=None, owner_link: str = ""
) -> ui.Link | ui.Action | None:
    record = model.record
    if not owner:
        pages = get_pages_by_path(app.page_routes.all())
        if page := pages.get(f"/{models.snake_name(record.name)}/add"):
            return ui.Link(page.label, page=page.name, icon="plus")
    if record.name not in app.manifest.subjects or record.saves:
        return
    entries = [
        entry
        for entry in actions.list_add_entries(record, app.manifest, model.records)
        if entry.name != owner_link
    ]
    if holds_rows_in_a_row(entries, model.records):
        return
    module = sys.modules[f"{app.package}.manifest"]
    services = registry.service_registry.list_sign_in_services()
    fields = [await get_form_field(module, entry, model.records, services) for entry in entries]
    operation = actions.get_record_operation("add", record)
    account = await Account.get_current(db_session())
    forms[operation] = add_options(app, record, entries, account)
    if owner:
        forms[operation].owner = owner.get_title(ZoneInfo(Account.get_local_timezone(account)))
    return ui.Action(
        label=record.action_label("Add"),
        icon="plus",
        operation=operation,
        fields=fields,
        arguments={owner_link: owner.read_value(owner.record.key_field.name)} if owner else {},
    )


async def get_list_page(
    app: type[App],
    record: spec.Record,
    *,
    view: spec.AppView | None = None,
    view_kind: str | None = None,
    month: date | None = None,
    is_home: bool = False,
) -> ui.Page:
    """A home with one list always opens that list, including its single-row state."""
    model = getattr(sys.modules[f"{app.package}.manifest"], record.name)
    account = await Account.get_current(db_session())
    description = (view.description if view else record.description) or (
        app.description if is_home else ""
    )
    shown = spec.RecordView(table=view.table) if view else record.get_view(view_kind)
    forms = {}
    add = await get_add_control(app, model, forms)
    page = {"forms": forms}
    section, refresh = await get_list_section(
        app,
        model,
        shown,
        account,
        month=month,
        add=add,
        page=page,
    )
    controls = []
    if add:
        if page.get("question_count") != 1:
            add.tone = "primary"
        if page["list_total"]:
            controls.append(add)
    filters = []
    metrics = await get_app_metrics(app, account, empty=not page["list_total"])
    if not view and (metrics or page["list_total"]) and (switch := get_view_switch(record, shown)):
        filters.append(switch)
    add_entries = actions.list_add_entries(record, app.manifest, model.records) if add else []
    links, notices = await connection_blocks(
        app, account, record, [], {}, adding=add_entries, listing=True
    )
    if notices and add and notices[0].controls and page.get("question_count") != 1:
        notices[0].controls[0].tone = "primary"
        add.tone = "default"
    blocks = [*notices]
    if not page["list_total"]:
        blocks.append(section)
    elif len(section.blocks) > 1:
        blocks.append(section.blocks.pop(0))
    if metrics:
        blocks.append(metrics)
    if page["list_total"]:
        blocks.append(section)
    blocks.extend(links)
    return schemas.ListPage(
        view.get_label() if view else record.get_list_label(),
        description=description,
        controls=controls,
        filters=filters,
        blocks=blocks,
        is_refreshed_with_dock=bool(refresh or metrics),
        **page,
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
    page: dict,
    add: ui.Link | ui.Action | None,
    heading: str = "",
    owner: models.StoredSubject | None = None,
    inline: bool = False,
) -> tuple[ui.Section, bool]:
    """The visible list, and whether a change beyond its stream can change the page."""
    manifest = app.manifest
    record = model.record
    name = models.snake_name(record.name)
    follows = model if record.name in manifest.subjects else None
    refresh = True
    count = await db_session().scalar(
        select(func.count()).select_from(model.get_visible_rows(account, owner))
    )
    page["list_total"] = count
    page["list_plural"] = record.get_plural()
    blocks = []
    if count and not owner and not view.table and follows:
        work = get_runs_needing_attention(app, [model.subject_type], account)
        statement = (
            select(model, work.c.run_id)
            .join(work, work.c.subject_id == cast(model.id, Text))
            .where(work.c.needs_answer, model.is_visible_to(account))
            .order_by(work.c.input_requested_at, work.c.run_id)
        )
        waiting = (await db_session().execute(statement)).all()
        if waiting:
            page["question_count"] = len(waiting)
            requests = await get_requests([run for _, run in waiting])
            pictures = await model.get_pictures(db_session(), [row for row, _ in waiting])
            zone = ZoneInfo(Account.get_local_timezone(account))
            questions = [
                question_item(
                    requests[run], row, pictures.get(row.id), zone, short=len(waiting) <= 3
                )
                for row, run in waiting
            ]
            blocks.append(ui.List(questions))
    if not count:
        if inline:
            blocks.append(ui.Text(f"No {record.get_plural()} yet."))
        else:
            blocks.append(get_empty_state(app, model, view, add, owner))
    elif view.calendar:
        month = month or datetime.now(ZoneInfo(Account.get_local_timezone(account))).date()
        blocks.append(await get_calendar(app, model, view.calendar, month, account, owner, page))
    elif view.chart:
        blocks.append(await get_chart(app, model, view.chart, account, owner, page))
    elif view.timeline:
        blocks.append(await get_timeline(app, model, view.timeline, account, owner, page))
    else:
        work = get_runs_needing_attention(app, [name], account)
        capped = not owner and count > models.BOARD_LIMIT
        related = None
        if capped and not view.table.group and manifest.list_listed_subjects(record):
            related = select(listed_work(app, model, account).subquery().c.owner_id)
        statement = model.select_list_rows(
            account, work, view.table, owner, capped=capped, related=related
        )
        if capped:
            statement = statement.limit(models.BOARD_LIMIT)
        rows = list(await db_session().scalars(statement))
        refresh = bool(
            manifest.list_listed_subjects(record) or record.counted_fields or count > len(rows)
        )
        blocks.extend(await get_table(app, model, rows, view.table, account, owner, page))
    if owner:
        name = f"list_{owner.record.find_list_of(record).name}"
    return ui.Section(name=name, title=heading, follows=follows, blocks=blocks), refresh


def get_empty_state(app, model, view, add, owner) -> ui.EmptyState:
    record = model.record
    place = "here" if view.table else f"on the {view.kind}"
    parent = next((other for other in model.records.values() if other.find_list_of(record)), None)
    creator = None
    controls = []
    if parent:
        field = parent.find_list_of(record)
        creator = next(
            (
                workflow
                for workflow in app.manifest.workflows
                if workflow.record == parent.name
                and any(
                    output.name == field.name for step in workflow.steps for output in step.outputs
                )
            ),
            None,
        )
    if add:
        description = f"Add the first {record.get_singular()} to see it {place}."
        controls.append(add)
    elif creator:
        description = (
            f"{record.get_list_label()} appear {place} when “{creator.get_label()}” is done."
        )
    elif parent and not owner:
        description = (
            f"{record.get_list_label()} are added from the page of their {parent.get_singular()}."
        )
        if parent.name in app.manifest.navigation_record_names:
            controls.append(
                ui.Link(f"Go to {parent.get_plural()}", page=get_list_link(app, parent).page)
            )
    else:
        description = "You cannot add one on this page."
    if view.table:
        for other in record.views:
            if timed := other.calendar or other.timeline:
                field = record.fields_by_name[timed.time.partition(".")[0]]
                label = field.get_label(record.name)
                description += f" Once “{label}” is set, it also shows on the {other.kind}."
    return ui.EmptyState(
        f"No {record.get_plural()} yet", description=description, controls=controls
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
    if links:
        # With two links to the owner, the add takes the list from the last one.
        return links[-1]


def needs_page(entries, records) -> bool:
    return len(entries) > 10 or any(
        entry.declaration.type == "markdown"
        or entry.declaration.fields
        or entry.declaration.many
        and entry.declaration.type in records
        for entry in entries
    )


def input_options(declaration, records, app, account) -> schemas.InputOptions:
    kind = declaration.type
    result = schemas.InputOptions(
        many=declaration.many,
        max_length=declaration.max_length,
        max_items=declaration.max_items,
        minimum=declaration.minimum,
        maximum=declaration.maximum,
    )
    if declaration.choices and kind != "agent":
        result.type = "choice"
    elif kind in records:
        linked = records[kind]
        if declaration.many:
            result.row_label = linked.get_label()
        else:
            result.empty = f"No {linked.get_plural()} yet."
            if (
                kind in app.manifest.subjects
                and not linked.saves
                and kind in app.manifest.navigation_record_names
            ):
                page = get_pages_by_path(app.page_routes.all()).get(
                    f"/{models.snake_name(linked.name)}/add"
                )
                result.add = ui.Link(
                    linked.action_label("Add"),
                    page=page.name if page else get_list_link(app, linked).page,
                    arguments={} if page else {"edit": actions.get_record_operation("add", linked)},
                    icon="plus",
                )
    elif service := registry.service_registry.list_sign_in_services().get(kind):
        result.type = "account"
        result.service = service.title
        if app:
            result.connect = getattr(app, kind).connect_url
    elif service := registry.service_registry.list_granted_account_services().get(kind):
        result.type = "account"
        result.service = service.title
        result.install = True
        if account and account.is_admin:
            result.connect = "/settings/connections"
    else:
        result.type = kind
    result.columns = {
        field.name: input_options(field, records, app, account)
        for field in row_columns(declaration, records)
    }
    return result


def form_options(entries, records, app, account) -> dict[str, schemas.InputOptions]:
    return {
        entry.name: input_options(entry.declaration, records, app, account) for entry in entries
    }


def list_form_previews(record, entries) -> list[dict]:
    """The preview of each field of the add form that has one. A field that the form
    does not ask for gives no preview."""
    asked = {entry.name for entry in entries}
    return [
        {"service": field.type, "field": field.name, "inputs": field.preview}
        for field in record.fields
        if field.preview and field.name in asked
    ]


def add_options(app, record, entries, account) -> schemas.FormOptions:
    records = {each.name: each for each in app.manifest.records}
    labels = [
        f"“{flow.get_label()}”"
        for flow in app.manifest.workflows
        if flow.record == record.name
        and flow.runs.on_record_add
        and any(step.ask for step in flow.steps)
    ]
    return schemas.FormOptions(
        kind="add",
        title=f"Add {record.get_singular()}",
        singular=record.get_singular(),
        description=record.description or "",
        after=f"Adding it also starts {' and '.join(labels)}." if labels else "",
        inputs=form_options(entries, records, app, account),
        page=needs_page(entries, records) or bool(list_form_previews(record, entries)),
    )


async def get_add_page(app, record, records, entries) -> ui.Page:
    module = sys.modules[f"{app.package}.manifest"]
    services = registry.service_registry.list_sign_in_services()
    fields = [await get_form_field(module, entry, records, services) for entry in entries]
    operation = actions.get_record_operation("add", record)
    link = get_list_link(app, record)
    action = ui.Action(
        label=record.action_label("Add"), operation=operation, tone="primary", link=link
    )
    account = await Account.get_current(db_session())
    return schemas.AddPage(
        f"Add {record.get_singular()}",
        description=record.description or "",
        parents=[link],
        blocks=[ui.Form(layout="inplace", fields=fields, action=action)],
        forms={operation: add_options(app, record, entries, account)},
        previews=list_form_previews(record, entries),
    )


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
    if row_columns(declaration, records):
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
        values = "\n".join(
            ("Yes" if each else "No") if declaration.type == "boolean" else str(each)
            for each in default or []
            # ast-grep-ignore: rule-2 -- Zero and False each occupy a line.
            if each is not None
        )
        return ui.TextAreaField(**shared, is_list=True, value=values)
    if declaration.type in records:
        model = getattr(module, declaration.type)
        session = db_session()
        account = await Account.get_current(session)
        visible = model.get_visible_rows(account)
        rows = (await session.scalars(select(aliased(model, visible)).order_by(visible.c.id))).all()
        zone = ZoneInfo(Account.get_local_timezone(account))
        titles = {row.id: row.get_title(zone) for row in rows}
        totals = Counter(titles.values())
        repeated = [row for row in rows if totals[titles[row.id]] > 1]
        record = model.record
        values = (
            await model.get_row_values(session, repeated, account, record.counted_fields)
            if repeated
            else {}
        )
        options = []
        for row in rows:
            text = titles[row.id]
            key = str(row.read_value(record.key_field.name))
            if totals[text] > 1:
                line = await get_title_line(row, values[row.id], account)
                text += f" · {line or key}"
            options.append(ui.Option(text, value=key, link=link if key == default else None))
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


def row_columns(declaration, records):
    if declaration.many and declaration.type in records:
        return [
            field
            for field in records[declaration.type].stored_fields
            if field.type not in ("guest", "approval")
        ]
    return declaration.fields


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
        for field in row_columns(declaration, records)
    ]
    rows = entry.default if declaration.many else [entry.default]
    return ui.RowsField(
        **shared,
        fields=columns,
        value=[row for row in rows or [] if row],
        max_rows=declaration.max_items,
        is_many=declaration.many,
    )


def holds_rows_in_a_row(entries: list[BodyEntry], records: dict) -> bool:
    """Whether a value of ``entries`` holds a field with ``fields`` of its own. A form
    cannot give rows inside a row."""
    return any(
        row_columns(field, records)
        for entry in entries
        for field in row_columns(entry.declaration, records)
    )


def list_form_starts(
    workflows: list[spec.AppWorkflow], records: dict
) -> list[tuple[spec.AppWorkflow, list[BodyEntry]]]:
    """Each workflow of ``workflows`` whose start a form can hold, with the entries of
    the start."""
    starts = []
    for workflow in workflows:
        entries = actions.list_start_entries(workflow, records)
        if not holds_rows_in_a_row(entries, records):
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
    return ui.SelectField(**shared, options=options, value=value)


def list_columns(model, rows, owner, table) -> list[str]:
    """The title always leads. Without a destination, include the fields that
    would otherwise be available only on the row page. A hidden field has a column
    only when ``columns`` names it."""
    record = model.record
    title = record.naming_field
    first = title.name if title else "key"
    if not title:
        sources = {field.name for row in rows if (field := row.title_source())}
        if len(sources) == 1 and all(row.title_source() for row in rows):
            first = next(iter(sources))
    elif not record.title_field and all(
        re.fullmatch(r"(?=\S*\d)\S+", row.key_text()) for row in rows
    ):
        first = next(
            (
                field.name
                for field in record.stored_fields
                if field.type == "time" and not field.many and not field.is_hidden
            ),
            first,
        )
    columns = [first]
    if record.columns:
        columns.extend(
            "status"
            if record.status_field and column.field == record.status_field.name
            else column.field
            for column in record.columns
        )
    if not record.columns or owner and not model.has_page():
        columns.extend(
            field.name
            for field in record.fields
            if not field.is_status
            and not field.is_image
            and not field.is_hidden
            and (field.type != "markdown" or not model.has_page())
        )
        if record.status_field:
            columns.append("status")
    if title and title.key and first != title.name:
        columns.append(title.name)
    if (image := record.image_field) and any(
        (file := row.read_value(image.name)) and not is_picture(file) for row in rows
    ):
        columns.append(image.name)
    omit = set()
    if record.title_field and record.key_field:
        omit.add(record.key_field.name)
    if not record.status_field:
        omit.add("status")
    if owner:
        omit.update(
            field.name
            for field in record.fields
            if field.type == owner.record.name
            and not field.many
            and all(row.read_value(field.name) == owner.id for row in rows)
        )
    elif (
        (group := record.fields_by_name.get(table.group))
        and group.type != "time"
        and group.name != first
    ):
        omit.add(group.name)
    return list(dict.fromkeys(name for name in columns if name not in omit or name == first))


async def get_table(
    app: type[App], model, rows: list, table: spec.Table, account: Account | None, owner, page: dict
) -> list[ui.Block]:
    """The cells, group heads and buttons in the same order as the list's pager."""
    record = model.record
    fields = record.fields_by_name
    columns = list_columns(model, rows, owner, table)
    first, *names = columns
    titles = {
        "key": record.get_label(),
        "status": record.status_field.get_label(record.name) if record.status_field else "Status",
    }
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
            key = (
                "status"
                if record.status_field and entry.field == record.status_field.name
                else entry.field
            )
            titles[key] = entry.label
        if entry.description and entry.field in columns:
            descriptions[entry.field] = entry.description
    counted = [field for field in record.counted_fields if descriptions or field.name in columns]
    statuses = await get_statuses_for_rows(app, model, rows, account)
    values = await model.get_row_values(db_session(), rows, account, counted)
    title_cells = await get_title_cells(model, rows, values, account)
    related = await get_listed_row_facts(app, model, rows, account) if not owner else {}
    group_field = None if owner else fields.get(table.group)
    zone = ZoneInfo(Account.get_local_timezone(account))
    today = datetime.now(zone).date()
    if group_field and group_field.name not in names:
        names.append(group_field.name)
    lookups = await get_lookups(model, names, rows, account, has_chips=True)
    granted = registry.service_registry.list_granted_account_services()
    path_accounts = {
        name: await granted[field.type].list_granted_accounts()
        for name, field in paths.items()
        if field.type in granted
    }
    decimals = {
        name
        for name in descriptions
        if name in fields
        and fields[name].type == "number"
        and not fields[name].many
        and any(
            value.get(name) and not float(value[name]).is_integer() for value in values.values()
        )
    }
    fractions = {
        name
        for name in names
        if name in fields
        and fields[name].type == "number"
        and fields[name].many
        and any(
            number and not float(number).is_integer()
            for row in rows
            for number in row.read_value(name) or []
        )
    }
    waiting = {
        key: status for key, status in statuses.items() if status.gate and not status.waiting_for
    }
    requests = await get_requests([status.run for status in waiting.values()] if not owner else [])
    short = {}
    if waiting and not owner:
        page["question_count"] = len(waiting)
        if len(waiting) <= 3:
            for row in rows:
                if row.id in waiting and can_answer_here(run := requests[waiting[row.id].run]):
                    short[row.id] = question_item(
                        run, row, title_cells[row.id].image, zone, short=True
                    )
    heads = Counter(
        (status.kind, status.is_approval) for key, status in waiting.items() if key not in short
    )
    order = list(heads)

    def priority(row):
        if row.id in waiting and row.id not in short:
            if owner:
                return 0, 0
            status = waiting[row.id]
            return 0, order.index((status.kind, status.is_approval))
        if (status := statuses.get(row.id)) and status.state in STOPPED_STATES:
            return 1, 0
        return (2 if related.get(row.id) else 3), 0

    if not table.group or owner:
        rows = sorted(rows, key=priority)
    if table.group == "status" and not owner:
        words = get_status_words(model, rows, statuses)
        by_id = {row.id: row for row in rows}
        rows = [by_id[key] for key in words]
    linked_lines = {}
    if group_field and group_field.type in model.records:
        linked = lookups[group_field.name]
        duplicates = Counter(row.get_title(zone) for row in linked.values())
        alike = [row for row in linked.values() if duplicates[row.get_title(zone)] > 1]
        if alike:
            linked_lines = await get_list_title_cells(app, type(alike[0]), alike, account)
    groups = Counter()
    table_rows = []
    for row in rows:
        title = title_cells[row.id]
        if record.naming_field and first != record.naming_field.name:
            title.text = (
                get_time_text(row.read_value(first), zone) if row.read_value(first) else "Not set"
            )
        status = statuses.get(row.id)
        title.related = related.get(row.id, [])
        if status and status.state and status.state != RunState.FINISHED:
            if row.id in waiting and not owner:
                if row.id not in short:
                    request = requests[status.run].input_request
                    title.button = "Answer" if request and request.get("questions") else "Review"
                    if table.group:
                        title.work = status
            else:
                title.work = status
                if status.can_retry and not owner:
                    title.button = "Try again"
        group = ""
        day = None
        group_value = group_field and row.read_value(group_field.name)
        if group_value and group_field.type == "time":
            day = group_value.astimezone(zone).date()
            group = get_day_group(day, today)
        cells = get_cells(row, names, lookups, values[row.id], zone, day, decimals=fractions)
        if owner:
            if title.work and title.work.state in STOPPED_STATES:
                title.work = title.work.model_copy(update={"failure": None})
        elif table.group == "status":
            group = words[row.id] or f"Other {record.get_plural()}"
            if words[row.id]:
                tone = constants.RECENT_STATES[status.state][1] if status.state else "neutral"
                title.group_state = ui.StatusValue(group, tone=tone)
        elif group_field and group_field.type in model.records:
            cell = cells[group_field.name]
            if group_value in linked_lines and (line := linked_lines[group_value].description):
                cell.text += f" · {line}"
            group = cell if cell.link else cell.text
        elif group_value and group_field.choices:
            group = spec.choice_label(group_value)
        elif heads and not table.group:
            if title.button in ("Review", "Answer"):
                n = heads[status.kind, status.is_approval]
                group = row_status_word(row, status)
                title.group_state = ui.StatusValue(group, tone="warning")
                verb = "waits" if n == 1 else "wait"
                title.group_note = f"{status.label} · {record.get_count(n)} {verb} for your answer"
            else:
                n = len(rows) - sum(heads.values())
                group = f"{n} other {record.get_singular() if n == 1 else record.get_plural()}"
        if group_field and not group:
            group = f"No {spec.in_sentence(group_field.get_label(record.name))}"
        if group:
            groups[str(group)] += 1
        for name, field in paths.items():
            held = lookups[name].get(row.id, [])
            if name in path_accounts:
                if not path_accounts[name]:
                    cells[name] = ui.TextValue("Not connected")
                    continue
                texts = [get_account_names(path_accounts[name], field, value) for value in held]
            else:
                texts = [
                    get_cell_text(get_value_cell(field, value, zone, day), zone) for value in held
                ]
            text = f"{', '.join(texts[:-1])} and {texts[-1]}" if len(texts) > 1 else "".join(texts)
            cells[name] = ui.TextValue(text)
        for name in names:
            if name not in descriptions:
                continue
            description = await get_description(descriptions[name], record, values[row.id], account)
            if description:
                cell = cells[name]
                cells[name] = ui.TextValue(
                    get_cell_text(cell, zone, decimals=name in decimals),
                    description=description,
                    link=cell.link if cell.value == "text" else None,
                )
        cells[first] = title
        table_rows.append(
            ui.TableRow([cells[name] for name in columns], group=group, key=str(row.id))
        )
    if table.group and not owner and len(rows) == page["list_total"]:
        for row, entry in zip(rows, table_rows, strict=True):
            title_cells[row.id].group_note = record.get_count(groups[str(entry.group)])
    numbers = [name for name, field in fields.items() if field.type == "number" and not field.many]
    n = len(columns) - 1 - ("status" in columns)
    if n >= 6 or owner and not model.has_page():
        layout = "sheet"
    elif n < 2 and not (heads and not table.group and not owner):
        layout = "items"
    else:
        layout = "wide" if n >= 4 else "ledger"
    page["list_layout"] = layout
    page["list_sort"] = {
        str(columns.index(name.lstrip("-"))): "descending" if name.startswith("-") else "ascending"
        for name in table.sort[:1]
        if name.lstrip("-") in columns
    }
    blocks = []
    if short:
        blocks.append(
            ui.Section(
                name="short_questions",
                title="Needs you",
                count=len(short),
                blocks=[ui.List(list(short.values()))],
            )
        )
    blocks.append(
        ui.Table(
            columns=[
                # The title cell is words, also when the key is a number.
                ui.TableColumn(
                    titles[name], align="end" if name in numbers and name != first else "start"
                )
                for name in columns
            ],
            rows=table_rows,
        )
    )
    return blocks


async def get_timeline(app, model, timeline, account, owner, page) -> ui.Timeline:
    """Keep the original timestamp precision and row order for ties. The reader's
    local day determines the groups and the direction on the screen."""
    record = model.record
    zone = ZoneInfo(Account.get_local_timezone(account))
    session = db_session()
    visible = model.get_visible_rows(account, owner)
    moment = visible.c[timeline.time]
    statement = select(aliased(model, visible))
    undated = statement.where(moment.is_(None)).order_by(visible.c.id)
    dated, left_out = (
        await session.execute(
            select(func.count(moment), func.count().filter(moment.is_(None))).select_from(visible)
        )
    ).one()
    fields = record.fields_by_name
    missing_values(
        page,
        record,
        list(await session.scalars(undated.limit(constants.MISSING_VALUES_ROWS))),
        left_out,
        zone,
        fields[timeline.time].get_label(record.name),
        undated=True,
    )
    newest = statement.where(moment.is_not(None)).order_by(moment.desc(), visible.c.id.desc())
    if not owner:
        # A tab shows each row that its owner lists, as its table does.
        newest = newest.limit(models.BOARD_LIMIT)
    # Two rows with the same time keep the order of their ids.
    rows = list(await session.scalars(newest))[::-1]
    if not rows:
        return ui.Timeline()
    if dated > len(rows):
        page["dated_total"] = dated
    omit = {"key", "status", timeline.time, *template_fields(record.title_description)}
    if record.naming_field:
        omit.add(record.naming_field.name)
    names = [name for name in list_columns(model, rows, owner, spec.Table()) if name not in omit]
    labels = {column.field: column.label for column in record.columns if column.label}
    values = await model.get_row_values(db_session(), rows, account, record.counted_fields)
    lookups = await get_lookups(model, names, rows, account)
    related = await get_listed_row_facts(app, model, rows, account)
    statuses = await get_statuses_for_rows(app, model, rows, account)
    decimals = {
        name
        for name in names
        if name in fields
        and fields[name].type == "number"
        and not fields[name].many
        and any(
            value.get(name) and not float(value[name]).is_integer() for value in values.values()
        )
    }
    paths = {}
    accounts = {}
    services = registry.service_registry.list_granted_account_services()
    for name in names:
        first, dot, last = name.partition(".")
        if dot:
            paths[name] = model.records[fields[first].type].fields_by_name[last]
            if service := services.get(paths[name].type):
                accounts[name] = await service.list_granted_accounts()
    items = []
    for row in rows:
        work = statuses.get(row.id)
        status = view_status(row, work)
        if (
            not status
            and record.status_field
            and (choice := row.read_value(record.status_field.name))
        ):
            status = ui.StatusValue(spec.choice_label(choice))
        cells = get_cells(row, names, lookups, values[row.id], zone)
        meta = []
        for name in names:
            if name in paths:
                field = paths[name]
                value = ", ".join(
                    get_account_names(accounts[name], field, part)
                    if name in accounts
                    else get_cell_text(get_value_cell(field, part, zone), zone)
                    for part in lookups[name].get(row.id, [])
                )
            else:
                field = fields[name]
                value = get_cell_text(cells[name], zone, decimals=name in decimals)
            if value:
                meta.append(f"{labels.get(name) or field.get_label(record.name)} {value}")
        if work and work.state in STOPPED_STATES and work.failure:
            meta.append(work.failure)
        items.append(
            schemas.RowItem(
                when=row.read_value(timeline.time),
                title=row.get_title(zone),
                description=await get_title_line(row, values[row.id], account),
                link=get_title_link(row),
                status=status,
                meta=" · ".join(meta),
                related=related.get(row.id, []),
                stopped=bool(work and work.state in (RunState.CANCELLED, RunState.ORPHANED)),
            )
        )
    return ui.Timeline(items)


def missing_values(page, record, rows, total: int, zone, label: str = "", *, undated=False):
    """Say how many rows a plot or dated view leaves out, and keep the titles and
    destinations of ``rows``, the first of them."""
    if not total:
        return
    subject = f"“{label}” is not set" if label else "No value is set"
    message = f"{subject} on {record.get_count(total)}:"
    if undated and total == page["list_total"]:
        message = f"{subject} on any {record.get_singular()} yet."
    page.setdefault("missing_values", []).append(
        schemas.MissingValues(
            message=message,
            rows=[ui.TextValue(row.get_title(zone), link=get_title_link(row)) for row in rows],
            total=total,
        )
    )


async def get_chart(app, model, chart: spec.Chart, account, owner, page) -> ui.Chart:
    """The database adds up the rows of each stored category, and the page reads the
    categories that the chart keeps. Different accounts can have the same name,
    including after removal."""
    session = db_session()
    record = model.record
    fields = record.fields_by_name
    category = fields[chart.categories]
    label = category.get_label(record.name)
    noun = spec.in_sentence(label)
    zone = ZoneInfo(Account.get_local_timezone(account))
    table = next((view.table for view in record.views if view.table), spec.Table())
    work = get_runs_needing_attention(app, [models.snake_name(record.name)], account)
    values = model.select_chart_rows(account, chart, work, table, owner)
    numbers = [values.c[f"n{index}"] for index in range(len(chart.series))]
    groups = (
        select(
            values.c.key,
            func.count().label("rows"),
            func.min(values.c.place).label("place"),
            func.min(values.c.id).label("row"),
            # A sum of no number is no number: it is different from zero.
            *(func.sum(number).label(number.name) for number in numbers),
        )
        .group_by(values.c.key)
        .subquery()
    )
    named = groups.c.key.is_not(None)
    timed = category.type == "time"
    start = func.regexp_replace(groups.c.key, "[0-9]+$", "")
    coded = []
    if category.type in ("text", "slug", None) and not category.choices:
        coded = [
            func.bool_and(groups.c.key.regexp_match("[0-9]$") & (func.char_length(start) <= 5)),
            func.count(start.distinct()),
        ]
    counts = select(
        func.count().filter(named),
        func.coalesce(func.sum(groups.c.rows).filter(named), 0),
        func.count(),
        func.coalesce(func.sum(groups.c.rows), 0),
        *coded,
    )
    total, included, all_groups, all_rows, *code = (await session.execute(counts)).one()
    code = code == [True, 1]
    ordered = timed or category.type == "number" or code
    if ordered:
        # An ordered axis keeps its last points, so a chart over time keeps the newest.
        last = [groups.c.key.desc()]
        if code:
            number = cast(func.substring(groups.c.key, "[0-9]+$"), Numeric)
            last = [number.desc(), groups.c.place.desc()]
        kept = select(groups).where(named).order_by(*last).limit(models.BOARD_LIMIT)
        points = (await session.execute(kept)).mappings().all()[::-1]
    else:
        total, included = all_groups, all_rows
        first = [groups.c.place]
        if chart.kind == "pie" or (
            chart.kind == "bar"
            and not category.choices
            and not (table.sort and table.sort[0].removeprefix("-") == category.name)
        ):
            first = [groups.c.n0.desc().nulls_last(), groups.c.place]
        elif category.choices:
            places = {choice: index for index, choice in enumerate(category.choices)}
            first = [case(places, value=groups.c.key), groups.c.place]
        # The rows with no category are the last category.
        kept = select(groups).order_by(named.desc(), *first).limit(models.BOARD_LIMIT)
        points = (await session.execute(kept)).mappings().all()
    keys = [point["key"] for point in points]
    rows = list(
        await session.scalars(select(model).where(model.id.in_([point["row"] for point in points])))
    )
    lookups = await get_lookups(model, [category.name], rows, account)

    # What the plot leaves out: a row with no place on an ordered axis, a row with no
    # number at all, and a row with no number for one series.
    left_out = []
    if ordered:
        left_out.append((label, values.c.key.is_(None)))
    no_number = and_(*(number.is_(None) for number in numbers))
    if len(numbers) > 1:
        left_out.append(("", no_number))
        left_out.extend(
            (fields[name].get_label(), number.is_(None) & ~no_number)
            for name, number in zip(chart.series, numbers, strict=True)
        )
    else:
        left_out.append((fields[chart.series[0]].get_label(), no_number))
    totals = (
        await session.execute(
            select(*(func.count().filter(condition) for _, condition in left_out))
        )
    ).one()
    for (name, condition), count in zip(left_out, totals, strict=True):
        if count:
            first_ids = list(
                await session.scalars(
                    select(values.c.id)
                    .where(condition)
                    .order_by(values.c.place)
                    .limit(constants.MISSING_VALUES_ROWS)
                )
            )
            by_id = {
                row.id: row
                for row in await session.scalars(select(model).where(model.id.in_(first_ids)))
            }
            missing_values(page, record, [by_id[row] for row in first_ids], count, zone, name)
    categories = []
    links = []
    common = ""
    if timed and keys:
        times = [value.astimezone(zone) for value in keys]
        days = Counter(value.date() for value in times)
        same_hour = len(times) > 1 and len({value.strftime("%H:%M") for value in times}) == 1
        if same_hour and times[0].strftime("%H:%M") != "00:00":
            common = f"All at {times[0]:%H:%M}"
        for value in times:
            day = value.strftime("%-d %b" if times[0].year == times[-1].year else "%-d %b %Y")
            clock = value.strftime("%H:%M")
            if len(days) == 1 and len(times) > 1:
                categories.append(clock)
            elif days[value.date()] > 1 or not same_hour and clock != "00:00":
                categories.append(f"{day}, {clock}")
            else:
                categories.append(day)
    else:
        lookup = lookups.get(category.name, {})
        decimals = category.type == "number" and any(
            key and not float(key).is_integer() for key in keys
        )
        for key in keys:
            # ast-grep-ignore: rule-2 -- Zero is a category.
            if key is None:
                name = f"No {noun}"
                if category.type in model.records:
                    links.append(None)
            elif category.type == "number" and round(key, 2) != key:
                # A rounded category can give two different points the same name.
                name = format(Decimal(str(key)), ",f").replace("-", "−")
            elif category.type in model.records:
                linked = lookup.get(key)
                name = linked.get_title(zone) if linked else f"No {noun}"
                links.append(get_title_link(linked) if linked else None)
            elif category.type == "user":
                name = lookup.get(key, "Account removed").partition("@")[0]
            elif category.type == "agent":
                name = lookup.get(key, "Agent removed")
            elif category.name in lookups:
                name = get_account_names(lookup, category, key)
            else:
                name = get_cell_text(get_value_cell(category, key, zone), zone, decimals=decimals)
            categories.append(name)

    series = [
        ui.ChartSeries(
            label=fields[name].get_label(), points=[point[number.name] for point in points]
        )
        for name, number in zip(chart.series, numbers, strict=True)
    ]
    over = "over time" if timed else f"by {noun}"
    names = [series[0].label, *(spec.in_sentence(one.label) for one in series[1:])]
    heading = ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1]
    notes = []
    if (timed or code) and len(categories) > 1:
        notes.append(f"{categories[0]} to {categories[-1]}")
    if common:
        notes.append(common)
    if included > total:
        notes.append(f"{record.get_count(included)} added up")
    if total > len(keys):
        # A chart in another order keeps its first points, as the list keeps its first rows.
        kept = f"{'Last' if ordered else 'First'} {len(keys)}"
        notes.append(
            f"{kept} of {record.get_count(total)}"
            if total == included
            else f"{kept} of {total:,} categories"
        )
    empty = ""
    # ast-grep-ignore: rule-2 -- A series of zeroes still has numbers.
    if categories and not any(point is not None for one in series for point in one.points):
        subject = f"“{series[0].label}” is not set" if len(series) == 1 else "No value is set"
        which = "the" if all_rows == 1 else "any of the"
        empty = f"{subject} on {which} {record.get_count(all_rows)}."
    page["chart_options"] = schemas.ChartOptions(
        axis="time" if timed else "ordered" if ordered else "name",
        label=f"{record.get_list_label()} {over}",
        range=" · ".join(notes),
        noun="date" if timed else noun,
        empty=empty,
        links=links,
    )
    return ui.Chart(
        kind=chart.kind,
        title=f"{heading} {over}" if len(names) <= 3 else "",
        categories=categories,
        category_label=label,
        series=series,
    )


async def get_calendar(app, model, calendar, month, account, owner, page) -> ui.Calendar:
    """Read the complete weeks of the month, plus the names of undated rows."""
    session = db_session()
    zone = ZoneInfo(Account.get_local_timezone(account))
    first = month.replace(day=1)
    last = month.replace(day=monthrange(month.year, month.month)[1])
    days = [first - timedelta(days=first.weekday()), last + timedelta(days=7 - last.weekday())]
    start, end = (datetime(day.year, day.month, day.day, tzinfo=zone) for day in days)
    events = model.select_calendar_rows(account, calendar, owner)
    moment = events.selected_columns.moment
    entries = (await session.execute(events.where(moment >= start, moment < end))).all()
    undated = events.where(moment.is_(None))
    left_out = await session.scalar(
        select(func.count()).select_from(undated.order_by(None).subquery())
    )
    named = await session.execute(undated.limit(constants.MISSING_VALUES_ROWS))
    record = model.record
    field, dot, last_name = calendar.time.partition(".")
    source = record.fields_by_name[field]
    if dot:
        source = model.records[source.type].fields_by_name[last_name]
    missing_values(
        page, record, [row for row, _, _ in named], left_out, zone, source.get_label(record.name)
    )
    options = schemas.CalendarOptions()
    if not any(first <= when.astimezone(zone).date() <= last for _, when, _ in entries):
        dates = events.order_by(None).subquery()
        month_start = func.date_trunc("month", func.timezone(zone.key, dates.c.moment))
        months = await session.scalars(
            select(month_start).distinct().where(dates.c.moment.is_not(None))
        )
        options.nearest = min(
            (value.date() for value in months),
            key=lambda day: (
                abs((day.year - first.year) * 12 + day.month - first.month),
                day < first,
            ),
            default=None,
        )
    if status_field := record.status_field:
        options.label = status_field.get_label(record.name)
        # A colour tells two choices apart. It says nothing about what a choice means.
        for index, choice in enumerate(status_field.choices):
            options.choices[spec.choice_label(choice)] = [1, 3, 5, 7][index % 4]
    page["calendar_options"] = options
    statuses = await get_statuses_for_rows(app, model, [row for row, _, _ in entries], account)
    items = [
        schemas.RowItem(
            when=when,
            title=row.get_title(zone),
            description=listed.get_title(zone) if listed else "",
            link=get_title_link(row),
            choice=get_row_status(row).default if status_field else "",
            status=view_status(row, statuses.get(row.id)),
        )
        for row, when, listed in entries
    ]
    return ui.Calendar(month, items)


def view_status(row, status: SubjectStatus | None) -> ui.StatusValue | None:
    if status and status.state and status.state != RunState.FINISHED:
        return ui.StatusValue(
            row_status_word(row, status), tone=constants.RECENT_STATES[status.state][1]
        )
    return None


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
    choices, then its other words in their order, and the rows with no word last. A row
    whose work finished has the word of its ``status`` field alone. The rows of one group
    keep the order of ``rows``."""
    words = {row.id: row_status_word(row, statuses[row.id]) for row in rows}
    for row in rows:
        status = statuses[row.id]
        # Finished work is no group. Its row stands with the rows of no status value.
        # ast-grep-ignore: rule-2 -- Only an approval has an answer, and False is "Rejected".
        if status and status.state == RunState.FINISHED and status.approved is None:
            words[row.id] = get_row_status(row).default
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
        places = 0
        if decimals or not number.is_integer():
            # Two places keep a column even. A value with more places keeps them all.
            places = max(2, -Decimal(repr(float(number))).as_tuple().exponent)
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


def listed_work(app: type[App], model, account: Account | None) -> Select:
    """Visible children that put their owner ahead of ordinary rows, even at the list limit."""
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
            )
        )
    listed_rows = union_all(*lists).subquery()
    listed_id = cast(listed_rows.c.id, Text)
    work = get_runs_needing_attention(app, subject_types, account)
    return (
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
        .order_by(
            listed_rows.c.owner_id,
            case((work.c.needs_answer, 0), else_=1),
            listed_rows.c.position,
            listed_rows.c.id,
        )
    )


async def get_listed_row_facts(
    app: type[App],
    model,
    rows: list,
    account: Account | None,
) -> dict[int, list[ui.StatusValue]]:
    """One link per record and state, in list order, for every visible child."""
    if not rows or not app.manifest.list_listed_subjects(model.record):
        return {}
    statement = listed_work(app, model, account)
    statement = statement.where(statement.selected_columns.owner_id.in_([row.id for row in rows]))
    found = (await db_session().execute(statement)).all()
    identities = [(app.name, subject_type, row_id) for _, subject_type, row_id, _, _ in found]
    named_rows = await get_rows_by_identity(app, identities, account)
    groups = defaultdict(list)
    for owner_id, subject_type, row_id, needs_answer, state in found:
        named = named_rows[app.name, subject_type, row_id]
        groups[owner_id, subject_type, needs_answer, state].append(named)
    facts = defaultdict(list)
    for (owner_id, _, needs_answer, state), group in groups.items():
        first = group[0]
        many = len(group) > 1
        title = (
            first.record.get_count(len(group))
            if many
            else f"“{first.get_title(ZoneInfo(Account.get_local_timezone(account)))}”"
        )
        reason = "failed" if state == RunState.FAILED else "were stopped" if many else "was stopped"
        if needs_answer:
            reason = "need you" if many else "needs you"
        link = ui.Link(subject=first)
        if many:
            link = ui.Link(
                page=f"{model.subject_type}.{model.record.find_list_of(first.record).name}",
                arguments={"row_id": str(owner_id)},
            )
        facts[owner_id].append(
            ui.StatusValue(
                f"{title} {reason}", tone="warning" if needs_answer else "danger", link=link
            )
        )
    return facts


async def get_description(
    template: str, record: spec.Record, values: dict, account: Account | None
) -> str:
    """Format direct substitutions. Expressions and filters still read stored values."""
    if not template or any(
        values.get(name) in (None, "", []) for name in template_fields(template)
    ):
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


async def get_title_line(row, values, account) -> str:
    record = row.record
    line = await get_description(record.title_description, record, values, account)
    if (
        not line
        and record.title_field
        and record.key_field
        and not row.read_value(record.title_field.name)
    ):
        line = f"{record.key_field.get_label()} {row.key_text()}"
    return line


async def get_list_title_cells(
    app: type[App], model, rows: list, account: Account | None
) -> dict[int, schemas.RowTitle]:
    counted = model.record.counted_fields if model.record.title_description else []
    values = await model.get_row_values(db_session(), rows, account, counted)
    return await get_title_cells(model, rows, values, account)


async def get_title_cells(model, rows, values, account) -> dict[int, schemas.RowTitle]:
    pictures = await model.get_pictures(db_session(), rows)
    zone = ZoneInfo(Account.get_local_timezone(account))
    return {
        row.id: schemas.RowTitle(
            row.get_title(zone),
            link=get_title_link(row),
            thumbnail=bool(model.record.image_field),
            image=pictures.get(row.id) if is_picture(pictures.get(row.id)) else None,
            description=await get_title_line(row, values[row.id], account),
        )
        for row in rows
    }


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
    *,
    decimals: Collection[str] = (),
) -> dict:
    """The cells of ``row`` for ``names``, by name. ``lookups`` is what ``get_lookups``
    gives for them, and ``values`` holds the number of each counted field. ``decimals``
    names each list of numbers that has a fraction in a row of the page. A title or key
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
            status = get_row_status(row)
            cells[name] = ui.StatusValue(status.default, tone="neutral")
            continue
        field = fields[name]
        if field.key or field.title:
            cells[name] = ui.TextValue(
                row.key_text() if field.key else row.get_title(zone), link=get_title_link(row)
            )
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
            text = get_account_names(lookups[name], field, row.read_value(name))
            cells[name] = ui.TextValue(text if lookups[name] else "Not connected")
        else:
            cells[name] = get_value_cell(
                field, row.read_value(name), zone, day, decimals=name in decimals
            )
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
    *,
    decimals: bool = False,
) -> ui.Value:
    """A single field, or the words of each value of a list in the same order. With
    ``decimals`` each number of a list has two places, as when one of them has a
    fraction."""
    # ast-grep-ignore: rule-2 -- A stored zero and False both have words of their own.
    if value is None or value == "":
        if field.type == "approval":
            return ui.TextValue("Not yet")
        return ui.TextValue("")
    if field.many:
        single = field.model_copy(update={"many": False})
        decimals = decimals or (
            field.type == "number" and any(n and not float(n).is_integer() for n in value)
        )
        texts = [
            get_cell_text(get_value_cell(single, each, zone, day), zone, decimals=decimals)
            or "Not set"
            for each in value
        ]
        layout = (
            "lines"
            if field.type == "time" or any(len(text) > 40 for text in texts)
            else "numbers"
            if field.type in ("number", "boolean")
            else "chips"
        )
        return schemas.Entries(", ".join(texts), entries=texts, layout=layout)
    if field.uses_choice_label:
        return ui.TextValue(spec.choice_label(value))
    match field.type:
        case "approval":
            approved_at = get_time_text(datetime.fromisoformat(value["at"]), zone, day, inline=True)
            return ui.TextValue(f"{value['by'].partition('@')[0]}, {approved_at}")
        case "guest":
            return ui.TextValue(
                value if value.startswith("+") else "A guest without a phone number"
            )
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

    def declare_page(path: str, name: str, label: str, read: PageFunction) -> PageRoute:
        if path in paths:
            return paths[path]
        read.__module__ = app.package
        read.__name__ = name
        return ui.page(path, label=label)(read)

    async def read_overview() -> ui.Page:
        return await get_overview_page(app)

    def make_view_page(view: spec.AppView) -> PageFunction:
        async def read_view() -> ui.Page:
            return await get_list_page(
                app, records[view.table.rows], view=view, is_home=not manifest.has_overview
            )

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
                view_kind=view,
                month=month,
                is_home=is_home,
            )

        return read_list

    def declare_list(record: spec.Record) -> PageRoute:
        name = models.snake_name(record.name)

        async def read_add() -> ui.Page:
            return await get_add_page(app, record, records, entries)

        listing = declare_page(
            f"/{name}", f"list:{name}", record.get_list_label(), make_list_page(record)
        )
        if record.name in manifest.subjects and not record.saves:
            entries = actions.list_add_entries(record, manifest, records)
            page = needs_page(entries, records) or bool(list_form_previews(record, entries))
            if entries and page and not holds_rows_in_a_row(entries, records):
                declare_page(f"/{name}/add", f"add:{name}", record.action_label("Add"), read_add)
        return listing

    def name_row_page(name: str, read: PageFunction) -> PageFunction:
        # A page is named for its function, and Druks finds its app by its module.
        read.__name__ = name
        read.__module__ = app.package
        return read

    def make_row_page(record: spec.Record) -> PageFunction:
        related = [field for field in record.fields if field.many and field.type in records]
        if len(related) == 1:
            kinds = tuple(view.kind for view in records[related[0].type].views) or ("table",)
        else:
            kinds = ("table",)

        async def read_row(
            row_id: int, view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await get_record_page(app, record, row_id, view_kind=view, month=month)

        return read_row

    def make_list_tab(record: spec.Record, field: spec.Field) -> PageFunction:
        """The page function of the tab for ``field``. Its address takes what the address
        of the list of that record takes."""
        kinds = tuple(view.kind for view in records[field.type].views) or ("table",)

        async def read_tab(
            row_id: int, view: Literal[kinds] | None = None, month: date | None = None
        ) -> ui.Page:
            return await get_record_page(
                app, record, row_id, list_field=field, view_kind=view, month=month
            )

        return read_tab

    def make_activity_tab(record: spec.Record) -> PageFunction:
        async def read_activity(row_id: int) -> ui.Page:
            return await get_record_page(app, record, row_id, activity=True)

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
        app._get_home_page = staticmethod(read_overview)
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
    owner = await row.get_owner()
    if owner and owner.has_page():
        account = await Account.get_current(db_session())
        if owner.is_visible_to(account):
            parents = await list_parent_links(app, owner)
            title = owner.get_title(ZoneInfo(Account.get_local_timezone(account)))
            return [*parents, ui.Link(title, subject=owner)]
    if row.record.name in app.manifest.navigation_record_names:
        return [get_list_link(app, row.record)]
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
    parents = []
    if record.name in app.manifest.navigation_record_names:
        link = get_list_link(app, record)
        parents.append(link)
        controls.append(ui.Link(f"Go to {record.get_plural()}", page=link.page, tone="primary"))
    return ui.Page(
        f"This {record.get_singular()} is not here",
        parents=parents,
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
    status = get_row_status(row) if record.name in manifest.subjects else None
    statuses = await get_statuses_for_rows(app, model, [row], account)
    values = await model.get_row_values(session, [row], account, record.counted_fields)
    description = await get_title_line(row, values[row.id], account)
    head = {
        "title": row.get_title(ZoneInfo(Account.get_local_timezone(account))),
        "description": description,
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


def question_fields(step, workflow, records, givers, shown: dict) -> list[dict]:
    """Labels and positions in the parked context. Older questions kept only the blocks,
    so a missing field or a boundary between two lists may be unknown."""
    fields = []
    record = records.get(workflow.record)
    for name in step.ask:
        entry = spec.find_asked(name, workflow, records, givers)
        if not entry:
            continue
        form = spec.get_asked_form(entry, records)
        field = {"name": name, "label": entry.get_label(workflow.record or ""), "form": form}
        if record and record.naming_field and name == record.naming_field.name:
            field["title"] = True
        if record and name in record.fields_by_name and record.fields_by_name[name].preview:
            field["preview"] = True
        if name in shown and shown[name] in (None, "", []):
            field["missing"] = True
        elif form == "questions":
            if name in shown:
                field["count"] = sum(bool(text) for text in shown[name])
            if entry.help:
                field["help"] = entry.help
        elif form == "file" and name in shown:
            field["file"] = ui.FileSummary.model_validate(shown[name]).model_dump(by_alias=True)
        elif form == "rows" and entry.type in records:
            field["plural"] = records[entry.type].get_list_label()
        fields.append(field)
    return fields


def joined_labels(labels: list[str]) -> str:
    words = [
        f"“{label}”" if len(label.split()) >= 3 else spec.in_sentence(label) for label in labels
    ]
    if len(words) > 3:
        words = [*words[:2], f"{len(words) - 2} more"]
    return ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]


def question_heading(workflow, step, fields, prompts, record, texts) -> str:
    if len(prompts) == 1:
        return prompts[0]
    short = [
        (field["label"], text)
        for field in fields
        if not field.get("title")
        and (text := texts.get(field["name"]))
        and len(text) <= 120
        and "\n" not in text
    ]
    if not prompts and len(short) == 1:
        [(label, value)] = short
        return value if value.endswith("?") else f"{label}: “{value}”"
    if prompts and all(text.endswith("?") for text in prompts):
        return f"Answer {len(prompts)} questions"
    name = step.get_label()
    if len(name.split()) >= 3 and not name.startswith("Ask ") and name != workflow.get_label():
        return name
    labels = joined_labels(
        [field["label"] for field in fields]
        or [spec.make_label(key.split(".")[-1]) for key in step.ask]
    )
    if step.approves:
        return f"Approve this {record.get_singular()}?" if record else f"Approve the {labels}?"
    if prompts:
        lists = [field["label"] for field in fields if field["form"] == "questions"]
        if lists:
            return f"Your note on each of the {joined_labels(lists)}"
    return f"Check the {labels}"


def question_step(workflow, ask):
    # Before ask steps kept their name, the step label was the heading.
    return next(
        (
            step
            for step in workflow.steps
            if step.ask
            and (
                step.name == ask["step"] if "step" in ask else step.get_label() == ask.get("label")
            )
        ),
        None,
    )


def describe_question(run: Run, ask: dict) -> dict:
    """Read the parked snapshot, including questions that predate field labels."""
    if run.input_gate != "ask":
        return ask
    if slug := ask.get("sign_in"):
        service = registry.service_registry.get(slug)
        title = service.title if service else spec.make_label(slug)
        return ask | {
            "label": f"Connect your {title} account",
            "app_title": registry.get_app(run.app).title,
        }
    if ask.get("allows"):
        # Earlier browser requests kept the site only in the question.
        label = ask.get("label", "")
        if label.startswith("Sign in to "):
            site = label.removeprefix("Sign in to ").partition(", so that ")[0]
            return ask | {"site": site, "label": f"Sign in to {site}"}
        if "browser profile for " in label:
            site = label.rpartition("browser profile for ")[2].removesuffix("?")
            return ask | {
                "site": site,
                "label": f"Allow “{run.label}” to use your {site} sign-in?",
            }
        return ask
    workflow = run.workflow.manifest if run.workflow else None
    if not workflow:
        return ask
    step = question_step(workflow, ask)
    if not step:
        return ask
    records = run.workflow.records
    record = records.get(workflow.record)
    if "step" not in ask:
        givers = run.workflow.givers
        fields = question_fields(step, workflow, records, givers, {})
        prompts = [q["prompt"] for q in ask.get("questions", [])]
        editable = {field["name"] for field in ask.get("editable_texts", [])}
        names = [
            field["name"]
            for field in fields
            if field["form"] == "text" and field["name"] not in editable
        ]
        values = [block["text"] for block in ask.get("context", []) if block["block"] == "text"]
        texts = dict(zip(names, values, strict=True)) if len(names) == len(values) else {}
        heading = question_heading(workflow, step, fields, prompts, record, texts)
        ask = ask | {"label": heading, "fields": fields}
    return ask | {
        "singular": record.get_singular() if record else "",
        "description": workflow.description,
        "after": after_question(run.workflow, step),
    }


def after_question(loaded, step) -> str:
    workflow = loaded.manifest
    following = workflow.steps[workflow.steps.index(step) + 1 :]
    if not following:
        return "Nothing else follows."
    next_step = following[0]
    if next_step.ask:
        return "You are then asked again."
    if next_step.uses and next_step.for_each:
        item = spec.in_sentence(spec.make_label(next(iter(next_step.for_each))))
        return f"“{spec.make_label(next_step.uses)}” then starts for each {item}."
    outputs = next_step.outputs
    if next_step.instruction:
        source = registry.get_app(loaded.app).manifest if loaded.app else workflow
        outputs = next(
            entry.outputs for entry in source.instructions if entry.name == next_step.instruction
        )
    if not outputs:
        return "The work then goes on."
    labels = joined_labels(
        [(spec.find_declaration(output, loaded.givers) or output).get_label() for output in outputs]
    )
    if next_step.instruction:
        return f"An agent then writes the {labels}."
    if next_step.call:
        slug = next_step.call.partition(".")[0]
        service = registry.service_registry.get(slug)
        return f"{service.title if service else spec.make_label(slug)} then gives the {labels}."
    if next_step.run:
        return f"A script then works out the {labels}."
    return f"The work then fills in the {labels}."


def question_words(run: Run) -> str:
    return describe_question(run, run.input_request or {}).get("label") or f"Review “{run.label}”"


def can_answer_here(run: Run) -> bool:
    ask = run.input_request or {}
    if (
        run.input_gate != "ask"
        or ask.get("presentation") != "in_app"
        or ask.get("questions")
        or ask.get("preview")
    ):
        return False
    texts = [entry["value"] for entry in ask.get("editable_texts", [])]
    pictures = values = 0
    short_text = False
    for block in ask.get("context", []):
        match block:
            case {"block": "facts", "facts": facts}:
                values += len(facts)
            case {"block": "text", "text": text} if len(text) <= 120 and "\n" not in text:
                short_text = True
                values += 1
            case {"block": "text" | "markdown", "text": text}:
                texts.append(text)
            case {"block": "image"}:
                pictures += 1
            case _:
                return False
    return (
        bool(texts or pictures or values)
        and values <= (5 if short_text and not texts else 4)
        and pictures <= 1
        and len(texts) <= 1
        and all(len(text) <= 300 for text in texts)
    )


def question_item(run: Run, row, image, zone: ZoneInfo, *, short: bool) -> schemas.WorkItem:
    ask = run.input_request or {}
    word = get_status_word(run.input_gate, run.state, is_approval=bool(ask.get("approves")))
    title = row.get_title(zone) if row else run.subject_key or run.label
    if not image and (preview := ask.get("preview")):
        pictures = (
            ui.FileSummary.model_validate(preview["values"][name])
            for part in ("file", "cover")
            for account in preview["accounts"]
            if (name := account["fields"].get(part))
        )
        image = next((picture for picture in pictures if is_picture(picture)), None)
    link = ui.Link(subject=row) if row else ui.Link(url=f"/runs/{run.id}")
    return schemas.WorkItem(
        title,
        link=link,
        image=image,
        meta=run.label if row or run.subject_key else "",
        state=ui.StatusValue(word, tone="warning"),
        detail=question_words(run),
        button="Answer" if ask.get("questions") else "Review",
        question=run.id if short and can_answer_here(run) else "",
        asked_at=run.input_requested_at,
    )


async def get_related_work(app, rows, account) -> list[schemas.WorkItem]:
    identities = [(row.subject_app, row.subject_type, str(row.id)) for row in rows]
    statuses = await app.get_statuses_for_subjects(db_session(), identities, account)
    groups = defaultdict(list)
    for row, identity in zip(rows, identities, strict=True):
        status = statuses[identity]
        if status.gate or status.state in STOPPED_STATES:
            groups[0 if status.gate and not status.waiting_for else 1 if status.gate else 2].append(
                (row, status)
            )
    asks = await get_requests(
        [status.run for group in groups.values() for _, status in group if status.gate]
    )
    items = []
    zone = ZoneInfo(Account.get_local_timezone(account))
    pictured = defaultdict(list)
    for group in groups.values():
        for row, _ in group:
            if row.record.image_field:
                pictured[type(row)].append(row)
    pictures = {
        model: await model.get_pictures(db_session(), rows) for model, rows in pictured.items()
    }
    for group in sorted(groups):
        for row, status in groups[group]:
            file = pictures.get(type(row), {}).get(row.id)
            image = file if is_picture(file) else None
            if group == 0:
                items.append(
                    question_item(asks[status.run], row, image, zone, short=len(groups[0]) <= 3)
                )
            else:
                detail = (
                    question_words(asks[status.run])
                    if status.gate
                    else (status.failure or "").partition("\n\n")[0]
                )
                items.append(
                    schemas.WorkItem(
                        row.get_title(zone),
                        link=ui.Link(subject=row),
                        image=image,
                        meta=status.label,
                        state=ui.StatusValue(
                            row_status_word(row, status),
                            tone="warning" if status.gate else "danger",
                        ),
                        detail=detail,
                        button="" if status.gate else "Open",
                        retry=status.run if status.can_retry else "",
                    )
                )
    return items


async def get_requests(ids: list[str]) -> dict[str, Run]:
    if not ids:
        return {}
    runs = await db_session().scalars(select(Run).where(Run.id.in_(ids)))
    return {run.id: run for run in runs}


async def connection_blocks(
    app, account, record, form_starts, disabled, *, adding=(), listing=False
):
    """Offer personal sign-ins directly. Only an admin can install a service."""
    signs = registry.service_registry.list_sign_in_services()
    grants = registry.service_registry.list_granted_account_services()
    fields = {field.type: field for field in record.fields} if record else {}
    required = set()
    for entry in adding:
        fields.setdefault(entry.declaration.type, entry.declaration)
        if entry.is_required:
            required.add(entry.declaration.type)
    if record:
        required.update(field.type for field in record.fields if field.key or field.preview)
    needed = defaultdict(list)
    for workflow, entries in form_starts:
        for entry in entries:
            fields.setdefault(entry.declaration.type, entry.declaration)
            if entry.is_required:
                needed[entry.declaration.type].append(workflow)
    links = []
    notices = []
    for slug, field in fields.items():
        if slug in signs:
            service = signs[slug]
            url = getattr(app, slug).connect_url
            if await service.list_for_account(account):
                if not record:
                    links.append(ui.Link(f"Connect a {service.title} sign-in", url=url))
                elif not listing:
                    links.append(ui.Text(f"{service.title} is connected."))
                    links.append(ui.Link("Connect another account", url=url))
                continue
            controls = [ui.Link(f"Connect {service.title}", url=url)]
        elif slug in grants:
            service = grants[slug]
            if await service.list_granted_accounts():
                continue
            controls = (
                [ui.Link("Open Connections", url="/settings/connections")]
                if account and account.is_admin
                else []
            )
        else:
            continue
        if not needed[slug] and slug not in required:
            if not record or field.name not in record.fields_by_name or listing:
                links.append(ui.Text(f"{field.get_label()}: Not connected"))
            if not controls:
                links.append(ui.Text(f"Ask an admin to connect {service.title}."))
            links.extend(controls)
            continue
        for workflow in needed[slug]:
            disabled[actions.get_start_operation(workflow)] = "Not connected"
        if needed[slug]:
            reason = f"“{needed[slug][0].get_label()}” cannot start until you connect it."
        else:
            reason = f"You cannot choose “{field.get_label()}” until you connect it."
        if slug in grants:
            reason += " " + (
                f"Install {service.title} in Settings → Connections."
                if controls
                else f"Ask an admin to connect {service.title}."
            )
        notices.append(
            ui.Callout(
                reason, title=f"{service.title} is not connected", tone="warning", controls=controls
            )
        )
    return links, notices


def header_controls(
    starts: list[ui.Action],
    *,
    edit: ui.Link | None = None,
    add: ui.Link | ui.Action | None = None,
    primary: ui.Action | ui.Link | None = None,
) -> list[ui.Link | ui.Action | ui.Menu]:
    """Keep the main action in reach. Menus cannot contain other menus."""
    if primary:
        primary.tone = "primary"
    tasks = [ui.Menu("Start a task", starts)] if len(starts) >= 3 else starts
    controls = [control for control in [edit, *tasks, add] if control]
    if len(controls) < 2 or len(controls) == 2 and sum(len(c.label) for c in controls) <= 40:
        return controls
    main = tasks[0] if len(starts) >= 3 and primary in starts else primary or controls[0]
    others = [control for control in controls if control is not main]
    if len(starts) >= 3 and tasks[0] in others:
        # A second menu cannot nest inside More.
        others = [control for control in [edit, *starts, add] if control and control is not main]
    return [ui.Menu("More", others), main]


async def get_remove_action(app: type[App], row, head: dict, account) -> ui.Action:
    record = row.record
    warnings = []
    lists = [
        (row.records[field.type], count)
        for field in record.fields
        if field.many and field.type in row.records
        if (count := head["tab_counts"][f"{row.subject_type}.{field.name}"])
    ]
    if lists:
        counts = " and ".join(listed.get_count(count) for listed, count in lists)
        verb = "is" if sum(count for _, count in lists) == 1 else "are"
        warnings.append(f"Its {counts} {verb} removed too.")
    kinds = [workflow.kind for workflow in app.workflows.all() if workflow.subject is type(row)]
    if kinds:
        runs = Run.get_open_subjects(
            workflows=kinds, states=ACTIVE_STATES, account=account
        ).subquery()
        active = await db_session().scalars(
            select(runs.c.kind)
            .where(runs.c.subject_type == row.subject_type, runs.c.subject_id == str(row.id))
            .order_by(runs.c.created_at.desc(), runs.c.run_id.desc())
        )
        labels = [f"“{app.workflows.get(kind).get_label()}”" for kind in active]
        if labels:
            verb = "stops" if len(labels) == 1 else "stop"
            warnings.append(f"{' and '.join(labels)} {verb}.")
    warnings.append("You cannot undo this.")
    destination = ui.Link(url=f"/{app.name}")
    if manifest_list := head["parents"]:
        destination = manifest_list[-1]
    return ui.Action(
        label=record.action_label("Remove"),
        operation=actions.get_record_operation("remove", record),
        arguments={"row_id": str(row.id)},
        tone="danger",
        confirm="\n".join(warnings),
        link=destination,
    )


def template_fields(template: str) -> set[str]:
    """Only direct substitutions show the value itself. A calculation doesn't replace it."""
    return set(re.findall(r"{{\s*record\.(\w+)\s*}}", template or ""))


def is_picture(file) -> bool:
    return bool(
        file
        and file.content_type
        in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif"}
    )


async def get_record_page(
    app: type[App],
    record: spec.Record,
    row_id: int,
    *,
    list_field: spec.Field | None = None,
    activity: bool = False,
    view_kind: str | None = None,
    month: date | None = None,
) -> ui.Page:
    """Compose the row once for all its addresses. A saved tab address still opens
    that list or history when it fits into Overview today. No part of the page shows
    a hidden field, unless ``metrics`` names it."""
    manifest = app.manifest
    module = sys.modules[f"{app.package}.manifest"]
    session = db_session()
    account = await Account.get_current(session)
    try:
        row, work, values, head = await get_row_and_head(app, record, row_id, account)
    except ObjectNotFound:
        return get_missing_row_page(app, record)
    records = row.records
    model = type(row)
    zone = ZoneInfo(Account.get_local_timezone(account))
    arguments = {"row_id": str(row.id)}
    fields = record.fields_by_name
    lists = [field for field in record.fields if field.many and field.type in records]
    entries = actions.list_edit_entries(record, records)
    services = registry.service_registry.list_sign_in_services()
    overview = not list_field and not activity
    edit = None
    if entries and not list_field:
        edit = ui.Link(
            record.action_label("Edit"), page=row.subject_type, arguments={**arguments, "edit": "1"}
        )
    removes = [await get_remove_action(app, row, head, account)] if overview and work else []
    boxes = []
    shown = set()
    if source := row.title_source():
        shown.add(source.name)
    if record.key_field and record.title_field:
        shown.add(record.key_field.name)
    if is_picture(image := (await model.get_pictures(session, [row])).get(row.id)):
        head["image"] = ui.FileSummary.model_validate(image)

    in_header = shown.copy()
    question_count = 0
    full_width_question = False
    if work and work.gate:
        run = await session.get(Run, work.run)
        if work.waiting_for:
            boxes.append(
                ui.Callout(question_words(run), title=row_status_word(row, work), tone="warning")
            )
        else:
            attention = await list_rows_needing_attention(app, account)
            head["question_links"] = [
                ui.Link(subject=subject) for subject, needs_answer, *_ in attention if needs_answer
            ]
            question_count = 1
            asked = run.input_request or {}
            full_width_question = bool(asked.get("preview")) or any(
                block["block"] == "table" for block in asked.get("context", [])
            )
            workflow = app.workflows.get(work.kind).manifest
            step = question_step(workflow, asked)
            if approves := asked.get("approves"):
                shown.add(approves)
                # The card holds a snapshot. A newer value on the row must still be visible.
                approval = fields[approves]
                current = record.get_covered_values(
                    approval, {name: row.read_value(name) for name in approval.covers}
                )
                shown.update(
                    name
                    for name, value in asked.get("covered_values", {}).items()
                    if value not in (None, "", []) and current.get(name) == value
                )
            elif step:
                shown.update(
                    name
                    for name in step.ask
                    if name in fields
                    and fields[name] in record.stored_fields
                    and row.read_value(name) not in ("", None, [])
                )
            boxes.append(ui.GateControls(row))
    elif work and work.state in (*STOPPED_STATES, RunState.SCHEDULED, RunState.RUNNING):
        boxes.append(ui.GateControls(row))

    description_names = template_fields(record.title_description)
    if (
        description_names & shown
        or (len(head["description"]) > 120 or len(head["description"].splitlines()) > 4)
        and description_names
    ):
        head["description"] = ""
    if head["description"]:
        shown.update(name for name in description_names if values.get(name) not in (None, "", []))
    if record.url:
        text = await get_rendered_text(record.url, record=values)
        if address := get_web_address(text):
            label = f"Open on {address.host.removeprefix('www.')}"
            if match := re.fullmatch(r"\s*{{\s*record\.(\w+)\s*}}\s*", record.url):
                shown.add(match[1])
                in_header.add(match[1])
                label = text.removeprefix("https://").removeprefix("www.")
            head["external"] = ui.Link(label, url=text)

    if head["description"]:
        in_header.update(description_names)
    line_count = 0
    approvals = {}
    if manifest.has_activity(record):
        related = await row.list_related_subjects(account)
        identities = [
            (each.subject_app, each.subject_type, str(each.id)) for each in [row, *related]
        ]
        history = Event.select_activity(app.name, identities, 200)
        events = (await session.scalars(history)).all()
        line_count = len(events)
        for event in events:
            if (
                event.type == "workflow.running"
                and event.subject_type == row.subject_type
                and event.subject_id == str(row.id)
                and (approved := event.payload.get("approves"))
            ):
                approvals.setdefault(approved, event)
    if line_count > 10 or activity:
        path = (
            "row-activity" if "activity" in fields and fields["activity"] in lists else "activity"
        )
        head["activity_tab"] = f"{row.subject_type}.{path}"
    has_tabs = bool(head.get("activity_tab") or list_field or len(lists) >= 2)
    if lists and any(head["tab_counts"].values()):
        children = await row.list_descendants(account)
        pending = await get_related_work(app, children, account)
        question_count += sum(
            bool(item.question or item.button in ("Review", "Answer")) for item in pending
        )
        if pending:
            boxes.append(ui.List(pending))
            hidden = {item.link.subject.subject_type for item in pending[3:]}
            for field in lists:
                listed = row.get_model(field.type)
                if listed.has_page() and hidden == {listed.subject_type}:
                    n = len(pending) - 3
                    noun = listed.record.get_singular() if n == 1 else listed.record.get_plural()
                    label = f"{n} more {noun}"
                    if not has_tabs or field == list_field:
                        head["related_more"] = ui.Link(label, url=f"#list_{field.name}")
                    else:
                        head["related_more"] = ui.Link(
                            label, page=f"{row.subject_type}.{field.name}", arguments=arguments
                        )
                    break
    head["question_count"] = question_count
    starts = [
        workflow
        for workflow in manifest.list_start_workflows(record)
        if not (
            work
            and work.kind == f"{app.name}.{workflow.name}"
            and (work.gate and not work.waiting_for or work.can_retry)
        )
    ]
    form_starts = list_form_starts(starts, records)
    forms = {}
    head["forms"] = forms
    if removes:
        forms[removes[0].operation] = schemas.FormOptions(
            kind="remove", title=f"Remove {head['title']}?"
        )
    buttons = await list_start_actions(module, form_starts, records, services, forms, row)
    disabled = {}
    for workflow, inputs in form_starts:
        operation = actions.get_start_operation(workflow)
        if (
            work
            and work.kind == f"{app.name}.{workflow.name}"
            and work.state in (RunState.RUNNING, RunState.SCHEDULED, RunState.PARKED)
        ):
            disabled[operation] = ""
        elif workflow.needs:
            missing = await actions.list_empty_needs(
                session, module, workflow, records, None, row, guest=None
            )
            for path in missing:
                first = path.partition(".")[0]
                if first not in fields or any(first == entry.name for entry in inputs):
                    continue
                owner = record
                for part in path.split("."):
                    field = owner.fields_by_name[part]
                    label = spec.in_sentence(field.get_label(owner.name))
                    needed = f"the {label} of the {owner.get_singular()}"
                    owner = records.get(field.type)
                if inputs:
                    form = forms[operation]
                    form.need = f"“{workflow.get_label()}” needs {needed}."
                    form.edit = await actions.needed_edit(
                        session, module, records, row, {}, {}, path
                    )
                else:
                    disabled[operation] = f"Needs {needed}."
                break
    head["disabled_starts"] = disabled
    for workflow in starts:
        if holds_rows_in_a_row(actions.list_start_entries(workflow, records), records):
            boxes.append(
                ui.Callout(
                    f"Start “{workflow.get_label()}” from Chat",
                    controls=[ui.Link("Open Chat", url="/chat")],
                )
            )
    links, notices = await connection_blocks(app, account, record, form_starts, disabled)
    if (
        notices
        and notices[0].controls
        and not boxes
        and buttons
        and all(button.operation in disabled for button in buttons)
        and not lists
    ):
        notices[0].controls[0].tone = "primary"
    boxes.extend(notices)
    names = [field.name for field in record.fields if field not in lists]
    lookups = await get_lookups(model, names, [row], account)
    cells = get_cells(row, names, lookups, values, zone)
    for field in lists:
        cells[field.name] = ui.NumberValue(head["tab_counts"][f"{row.subject_type}.{field.name}"])
    metric_names = [
        m.field
        for m in record.metrics
        if (fields[m.field].type in ("number", "time", "duration") or fields[m.field] in lists)
        and m.field not in shown
    ]
    metrics = []
    edit_metrics = {}
    if metric_names:
        holder = record.model_copy(
            update={"metrics": [entry for entry in record.metrics if entry.field in metric_names]}
        )
        figures = await get_metrics(holder, cells, record=values)
        edit_metrics = dict(zip(metric_names, figures.metrics, strict=True))
        if not (work and work.gate and not work.waiting_for) or list_field or activity:
            metrics.append(figures)
            shown.update(metric_names)
            for entry, metric in zip(holder.metrics, figures.metrics, strict=True):
                if metric.description:
                    shown.update(template_fields(entry.description))
    add = None
    listing = []
    wide = False
    inline = overview and not has_tabs and lists
    selected = lists[0] if inline else list_field
    empty_action = False
    if selected:
        listed = row.get_model(selected.type)
        name = f"{row.subject_type}.{selected.name}"
        count = head["tab_counts"][name]
        view = listed.record.get_view(view_kind)
        wide = len(listed.record.views) > 1 or not view.table
        if listed.record.name in manifest.subjects and (
            link := find_owner_link(listed.record, record, manifest, records)
        ):
            add = await get_add_control(app, listed, forms, owner=row, owner_link=link)
        if count and (switch := get_view_switch(listed.record, view)):
            head["filters"] = [switch]
        section, refresh = await get_list_section(
            app,
            listed,
            view,
            account,
            month=month,
            owner=row,
            heading=selected.get_label() if inline else "",
            page=head,
            add=add,
            inline=bool(inline),
        )
        if inline:
            section.count = count
            wide |= head.get("list_layout") in ("wide", "sheet")
        if not count and not inline:
            if not add:
                creator = next(
                    (
                        flow
                        for flow, _ in form_starts
                        if any(
                            out.name == selected.name for step in flow.steps for out in step.outputs
                        )
                    ),
                    None,
                )
                if creator:
                    operation = actions.get_start_operation(creator)
                    add = next(button for button in buttons if button.operation == operation)
                    buttons.remove(add)
                    section.blocks[0].controls.append(add)
            if add:
                empty_action = True
                if not (question_count == 1 or work and work.can_retry):
                    add.tone = "primary"
                add = None
        listing = [section]
        head["is_refreshed_with_dock"] |= refresh
    if not overview:
        content = [ui.SubjectActivity(row)] if activity else listing
        return schemas.RecordPage(
            **head,
            controls=header_controls(buttons)
            if empty_action
            else row_controls(buttons, edit, add, work, question_count, disabled),
            blocks=[*boxes, *metrics, *content],
        )

    main = []
    facts = []
    files = []
    missing = []
    editable_missing = [
        entry.label for entry in entries if row.read_value(entry.name) in (None, "", [])
    ]
    inputs = await list_edit_fields(module, entries, records, services, lookups, row)
    edits = dict(zip([entry.name for entry in entries], inputs, strict=True))
    edit_facts = []
    edit_texts = []
    edit_files = []
    edit_missing = []
    edit_lists = []
    if inputs and (
        not record.naming_field
        or record.title_field
        and not row.read_value(record.title_field.name)
    ):
        head["edit_title"] = record.get_singular()
    drawn = set()
    for field in record.fields:
        if field.is_hidden or not field.preview or field.name in shown:
            continue
        if not (held := row.read_value(field.name)):
            continue
        preview_fields = {}
        preview_values = {}
        for part, candidates in field.preview.items():
            for candidate in candidates:
                if value := row.read_value(candidate):
                    preview_fields[part] = candidate
                    preview_values[candidate] = (
                        ui.FileSummary.model_validate(value) if part in ("file", "cover") else value
                    )
                    if part != "file":
                        drawn.add(candidate)
                    break
        accounts = lookups[field.name]
        head.setdefault("drawings", []).append(
            {
                "label": field.get_label(),
                "accounts": [
                    {
                        "service": field.type,
                        "account": accounts.get(ident, "Account removed"),
                        "fields": preview_fields,
                    }
                    for ident in (held if field.many else [held])
                ],
                "values": preview_values,
                "markdown": any(
                    part == "text" and fields[name].type == "markdown"
                    for part, name in preview_fields.items()
                ),
            }
        )
        drawn.add(field.name)
        main.append(ui.Section(name=f"drawing_{len(head['drawings']) - 1}", blocks=[]))
    has_values = False
    previous_picture = None
    for field in record.fields:
        name = field.name
        label = field.get_label(record.name)
        if field in lists:
            tab = f"{row.subject_type}.{name}"
            count = head["tab_counts"][tab]
            metric = edit_metrics.pop(name, None)
            edit_lists.append(
                ui.Fact(
                    label,
                    ui.TextValue(
                        records[field.type].get_count(count),
                        link=ui.Link(page=tab, arguments=arguments),
                        description=metric.description if metric else "",
                    ),
                )
            )
            if field == selected and not wide:
                main.extend(listing)
            continue
        if field.is_hidden and name not in metric_names:
            continue
        cell = cells[name]
        if field.type in records:
            cell = await get_linked_row_cell(lookups[name].get(row.read_value(name)), account)
        if field.is_counted:
            if field.count_key == "count" and field.path in {each.name for each in lists}:
                continue
            if not cell.to_text():
                cell = ui.TextValue("None yet")
            has_values |= bool(values.get(name))
        elif field.type == "approval":
            if cell.text == "Not yet" and (event := approvals.get(name)):
                answer = event.payload["result"]
                who = (answer.get("answered_by") or "A person").partition("@")[0]
                when = get_time_text(event.created_at, zone, inline=True)
                decision = (
                    "rejected it"
                    if answer.get("action") == "stop"
                    else "approved an earlier version"
                )
                cell.description = f"{who} {decision}, {when}"
                if changed := answer.get("changed_fields"):
                    retry = []
                    for index, (flow, _) in enumerate(form_starts):
                        if any(step.approves == name for step in flow.steps):
                            button = buttons.pop(index)
                            form_starts.pop(index)
                            button.label = f"{flow.get_label()} again"
                            retry.append(button)
                            break
                    boxes.append(
                        ui.Callout(
                            f"The approval is not valid: {', '.join(changed.values())} "
                            "changed while the question was open.",
                            title=f"{label} was not recorded",
                            tone="warning",
                            controls=retry,
                        )
                    )
        elif not (field.key or field.title or field.is_status or field.type == "boolean"):
            has_values |= row.read_value(name) not in (None, "", [])
        read = name not in shown and name not in drawn
        aside = edits and name not in edits and name not in in_header and name not in edit_metrics
        if not read and not aside:
            continue
        if not cell.to_text().strip():
            if read:
                missing.append(label)
            if aside:
                edit_missing.append(label)
            continue
        if field.is_status:
            continue
        if field.type == "file":
            file = row.read_value(name)
            if file.id in lookups[name]:
                gone = ui.Section(title=label, blocks=[ui.Text(constants.FILE_GONE)])
                if read:
                    files.append(gone)
                if aside:
                    edit_files.append(gone)
                continue
            media = is_picture(file) or file.content_type == "video/mp4"
            if media:
                preview = get_file_block(ui.FileSummary.model_validate(file))
                picture = ui.Section(title=label, blocks=[preview, ui.Files(files=[file])])
            if aside:
                edit_files.append(picture if media else ui.Files(title=label, files=[file]))
            if not read:
                continue
            if (
                media
                and not field.is_image
                and not any(name in drawing["values"] for drawing in head.get("drawings", []))
            ):
                if previous_picture and main[-1] is previous_picture:
                    main[-1] = ui.Columns([previous_picture, picture])
                    previous_picture = None
                else:
                    main.append(picture)
                    previous_picture = picture
            else:
                files.append(ui.Files(title=label, files=[file]))
            continue
        if field.type in ("markdown", "text", None):
            value = row.read_value(name)
            texts = [text for text in value if text] if field.many else [value]
            if field.type == "markdown" or any(
                len(text) > 120 or len(text.splitlines()) > 4 for text in texts
            ):
                block = ui.Markdown if field.type == "markdown" else ui.Text
                section = ui.Section(title=label, blocks=[block(text) for text in texts])
                if read:
                    main.append(section)
                if aside:
                    edit_texts.append(section)
                continue
        fact = ui.Fact(label, cell)
        if read:
            facts.append(fact)
        if aside:
            edit_facts.append(fact)
    if edits:
        operation = actions.get_record_operation("edit", record)
        forms[operation] = schemas.FormOptions(
            kind="edit", inputs=form_options(entries, records, app, account)
        )
        for entry in entries:
            if (
                entry.declaration.type == "file"
                and (file := row.read_value(entry.name))
                and file.id in lookups[entry.name]
            ):
                forms[operation].inputs[entry.name].gone = True
        for name, control in edits.items():
            if metric := edit_metrics.pop(name, None):
                control.help_text = f"{control.help_text} {metric.description}".strip()
        edit_facts.extend(edit_lists)
        aside = [ui.Metrics(list(edit_metrics.values()))] if edit_metrics else []
        if edit_facts:
            aside.append(ui.Facts(edit_facts))
        aside.extend([*edit_texts, *edit_files])
        if edit_missing:
            aside.append(ui.Facts([], missing=edit_missing))
        head["edit_aside"] = aside
        edit_boxes = boxes.copy()
        if work and work.gate and not work.waiting_for:
            item = question_item(run, row, image, zone, short=question_count <= 3)
            edit_boxes[0] = ui.List([item])
        head["edit_boxes"] = edit_boxes
        primary = question_count != 1
        head["edit_form"] = ui.Form(
            layout="inplace",
            fields=inputs,
            action=ui.Action(
                label="Save changes",
                operation=operation,
                arguments=arguments,
                tone="primary" if primary else "default",
            ),
        )
    start_box = False
    if not has_values and not any(head["tab_counts"].values()) and not boxes and not add:
        singular = record.get_singular()
        if edit and len(editable_missing) >= 3:
            start_box = True
            edit.tone = "primary"
            boxes.append(
                ui.Callout(
                    f"Start with the {spec.in_sentence(editable_missing[0])}, "
                    "then add what else you know.",
                    title=f"This {singular} is not filled in yet",
                    controls=[edit],
                )
            )
            edit = None
        elif not edits:
            writers = [
                button
                for button, (flow, _) in zip(buttons, form_starts, strict=True)
                if button.operation not in disabled
                and any(out.name in fields for step in flow.steps for out in step.outputs)
            ]
            if len(writers) == 1:
                [writer] = writers
                buttons.remove(writer)
                start_box = True
                writer.tone = "primary"
                boxes.append(
                    ui.Callout(
                        f"“{writer.label}” fills it in.",
                        title=f"This {singular} has nothing in it yet",
                        controls=[writer],
                    )
                )
    details = []
    if facts or missing:
        fill = None
        if edit and set(missing).intersection(editable_missing):
            fill = edit.model_copy(
                update={
                    "label": "Fill it in" if len(missing) == 1 else "Fill them in",
                    "tone": "default",
                }
            )
        details.append(ui.Facts(facts, missing=missing, fill=fill))
    details.extend([*files, *links])
    side = [ui.Section(name="details", title="Details", blocks=details)] if details else []
    history = []
    if line_count or work and work.state == RunState.FINISHED:
        controls = []
        if line_count > 10:
            controls.append(
                ui.Link(f"Show all {line_count}", page=head["activity_tab"], arguments=arguments)
            )
        lines = [ui.SubjectActivity(row)] if line_count else []
        history = [ui.Section(name="history", title="Activity", controls=controls, blocks=lines)]
        if work and work.state == RunState.FINISHED:
            head["cost"] = await AgentCall.get_cost_for_run(session, work.run)
    above = []
    if has_tabs or full_width_question or not boxes:
        above = [*boxes, *metrics]
        boxes = []
        metrics = []
    two_columns = (main or boxes or history) and len(facts) + len(files) >= 2
    if two_columns:
        body = [
            ui.Columns(
                [ui.Stack([*boxes, *metrics, *main, *history], gap="large"), *side],
                layout="sidebar",
            )
        ]
    else:
        body = [*boxes, *metrics, *main, *side, *history]
    if wide:
        body.extend(listing)
    return schemas.RecordPage(
        **head,
        controls=header_controls(buttons, edit=edit, add=add)
        if start_box
        else row_controls(buttons, edit, add, work, question_count, disabled),
        blocks=[*above, *body, *removes],
    )


def row_controls(starts, edit, add, work, question_count, disabled):
    primary = None
    if not (question_count == 1 or work and work.can_retry):
        primary = add
        if not primary and not (
            work and work.state in (*STOPPED_STATES, RunState.SCHEDULED, RunState.RUNNING)
        ):
            primary = next((start for start in starts if start.operation not in disabled), None)
    return header_controls(starts, edit=edit, add=add, primary=primary)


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
        listed = entry.declaration.many and entry.declaration.type in records
        value = None if listed else row.read_value(entry.name)
        link = None
        if listed:
            children = row.get_model(entry.declaration.type)
            session = db_session()
            account = await Account.get_current(session)
            visible = children.get_visible_rows(account, row)
            children_rows = (
                await session.scalars(select(aliased(children, visible)).order_by(visible.c.id))
            ).all()
            columns = row_columns(entry.declaration, records)
            nested = [
                BodyEntry(
                    column.name, column, column.get_label(), column.help, column.is_required, None
                )
                for column in columns
            ]
            related = await get_lookups(
                children, [column.name for column in columns], children_rows, account
            )
            value = []
            for child in children_rows:
                cells = await list_edit_fields(module, nested, records, services, related, child)
                value.append({cell.name: cell.value for cell in cells})
        elif entry.declaration.type in services:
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
        starting = dataclasses.replace(
            entry, default=entry.default if value in (None, "", []) else value
        )
        fields.append(await get_form_field(module, starting, records, services, link))
    return fields


async def list_start_actions(
    module,
    form_starts: list[tuple[spec.AppWorkflow, list[BodyEntry]]],
    records: dict,
    services: dict,
    forms: dict,
    row=None,
) -> list[ui.Action]:
    """One action for each workflow of ``form_starts``, which ``list_form_starts``
    gives, to start it on ``row``. A workflow with no record starts on no row.
    Each action shows the label of the workflow or its name in words. Only a
    single workflow with no label gets "Start" before its name.
    Each input has a field, as ``get_form_field`` says. An input named like a
    field takes the value of the row when the form leaves it empty. ``services`` gives
    each sign-in service by its slug."""
    app = registry.get_app_by_module(module.__name__)
    account = await Account.get_current(db_session())
    arguments = {"row_id": str(row.id)} if row else {}
    starts = []
    for workflow, entries in form_starts:
        operation = actions.get_start_operation(workflow)
        options = form_options(entries, records, app, account)
        stored = []
        for entry, declared in zip(entries, workflow.inputs, strict=True):
            if row and entry.name in row.record.fields_by_name:
                options[entry.name].from_row = True
                stored.append(dataclasses.replace(entry, default=declared.default))
        lookups = (
            await get_lookups(type(row), [entry.name for entry in stored], [row], account)
            if stored
            else {}
        )
        values = await list_edit_fields(module, stored, records, services, lookups, row)
        by_name = {field.name: field for field in values}
        fields = []
        for entry in entries:
            field = by_name.get(entry.name) or await get_form_field(
                module, entry, records, services
            )
            if entry.name in workflow.needs and field.field != "checkbox":
                field.is_required = True
            fields.append(field)
        label = workflow.get_label()
        ask = next((step for step in workflow.steps if step.ask), None)
        after = ""
        if ask:
            definitions = {
                field.name: field
                for field in app.workflows.get(f"{app.name}.{workflow.name}").givers
            }
            if row:
                definitions.update(row.record.fields_by_name)
            labels = joined_labels(
                [
                    definitions[name].get_label() if name in definitions else spec.make_label(name)
                    for name in ask.ask
                ]
            )
            verb = "to approve" if ask.approves else "about"
            after = f"You will be asked {verb} the {labels} before it finishes."
        forms[operation] = schemas.FormOptions(
            kind="start",
            title=label,
            description=workflow.description or "",
            owner=row.get_title(ZoneInfo(Account.get_local_timezone(account))) if row else "",
            after=after,
            inputs=options,
            page=needs_page(entries, records),
        )
        starts.append(
            ui.Action(
                label=workflow.get_start_label() if len(form_starts) == 1 else label,
                operation=operation,
                arguments=arguments,
                fields=fields,
            )
        )
    return starts
