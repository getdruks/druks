import contextlib
from collections import Counter
from datetime import datetime
from itertools import groupby
from operator import attrgetter
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import and_, case, func, null, select, tuple_, union_all

from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.schemas import (
    DashboardOverview,
    DashboardQuestion,
    DashboardReminder,
    DashboardRun,
    DashboardSchedule,
    DashboardSchedules,
    DashboardSection,
    DashboardWaitingCounts,
    ScheduledRun,
)
from druks.apps_box.pages import count_pages
from druks.chat.channels.base import Channel
from druks.chat.models import Message, Reminder
from druks.durable.dbos_state import latest_invocations
from druks.durable.engine import trigger_schedule
from druks.durable.enums import RunState
from druks.durable.exceptions import ScheduleUnavailable
from druks.durable.models import AgentCall, Artifact, Run
from druks.events.models import Event
from druks.manifests.pages import list_page_count_queries
from druks.registry import get_workflow, iter_apps, workflow_registry
from druks.schedules.models import Schedule
from druks.schedules.schemas import ScheduleResponse
from druks.schedules.service import get_details
from druks.settings import get_settings
from druks.teams.dependencies import require_schedule_access

PREVIEW_SIZE = 4
router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/waiting", response_model=DashboardWaitingCounts)
async def get_waiting_counts(
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
) -> DashboardWaitingCounts:
    response.headers["Cache-Control"] = "no-store"
    owners = {workflow.kind: workflow.app for workflow in await account.list_usable_workflows()}
    current = Run.get_dashboard_runs(account, list(owners))
    owner = case(owners, value=current.c.kind) if owners else null()
    waiting = (
        select(owner.label("app"), current.c.subject_type, current.c.subject_id)
        .where(current.c.state == RunState.PARKED)
        .cte()
    )
    app_files = {
        app.name: app for app in iter_apps() if app.has_app_file and app.name in owners.values()
    }
    # Home counts every question for the caller, even on a row the caller cannot see.
    counts = [select(waiting.c.app, null().label("page"), func.count()).group_by(waiting.c.app)]
    boxed = []
    # An App file gets its tile count from its pages. Each visible row counts once.
    for app in app_files.values():
        # The rows of an app of an apps box are in another database.
        if app.box:
            boxed.append(app)
            continue
        counts.extend(list_page_count_queries(app, waiting, account.id))
    question_count = (
        Message.select_open_questions(account.id)
        .order_by(None)
        .with_only_columns(func.count(Message.id))
    )
    total = (await session.execute(question_count)).scalar_one()
    by_app: Counter[str] = Counter()
    by_page: Counter[str] = Counter()

    for app_name, page, count in await session.execute(union_all(*counts)):
        if page:
            by_page[page] += count
            by_app[app_name] += count
        else:
            total += count
            if app_name and app_name not in app_files:
                by_app[app_name] += count

    if boxed:
        subjects = {app.name: [] for app in boxed}
        for app_name, subject_type, subject_id in await session.execute(
            select(waiting).where(waiting.c.app.in_(subjects))
        ):
            subjects[app_name].append({"subject_type": subject_type, "subject_id": subject_id})
        # A box can take seconds to answer.
        await session.commit()
        for app_name, pages in (await count_pages(boxed, subjects, account.id)).items():
            by_page.update(pages)
            by_app[app_name] += sum(pages.values())

    return DashboardWaitingCounts(total=total, by_app=by_app, by_page=by_page)


@router.get("/overview", response_model=DashboardOverview)
async def get_overview(
    session: SessionDep,
    response: Response,
    app: str | None = None,
    account: Account = Depends(current_account),
) -> DashboardOverview:
    response.headers["Cache-Control"] = "no-store"
    questions = []
    # ast-grep-ignore: rule-2 -- An empty app name must fail, not select every app.
    if app is not None:
        apps = {owner.name: owner for owner in await account.list_usable_apps()}
        if app not in apps:
            raise HTTPException(
                status_code=404, detail=f"Druks has no app '{app}'. Select an installed app."
            )
        workflows = apps[app].workflows.all()
    else:
        workflows = await account.list_usable_workflows()
        messages = await session.execute(Message.select_open_questions(account.id))
        questions = [
            DashboardQuestion(
                id=message.id,
                conversation=conversation.id,
                title=conversation.title or "",
                agent=conversation.agent.name if conversation.agent else None,
                question=message.question["question"],
                asked_at=message.created_at,
            )
            for message, conversation in messages
        ]
    owners = {workflow.kind: workflow.app for workflow in workflows}
    current_runs = Run.get_dashboard_runs(account, list(owners))
    section = case(
        (current_runs.c.state == RunState.PARKED, "needs_you"),
        (current_runs.c.state == RunState.RUNNING, "running"),
        else_="failed",
    )
    # Both request columns are NULL outside needs_you, so running and failed
    # order by updated_at alone.
    request_time = case(
        (current_runs.c.state == RunState.PARKED, current_runs.c.input_requested_at)
    )
    request_id = case((current_runs.c.state == RunState.PARKED, current_runs.c.run_id))
    ranked_runs = (
        select(
            current_runs,
            section.label("section"),
            func.count().over(partition_by=section).label("total"),
            func.row_number()
            .over(
                partition_by=section,
                order_by=(
                    request_time.asc(),
                    request_id.asc(),
                    current_runs.c.updated_at.desc(),
                    current_runs.c.run_id.desc(),
                ),
            )
            .label("position"),
        )
        .where(
            # A run with no subject is the current run of its own, so a newer run of its
            # workflow that finished for the same account ends its failure here.
            ~and_(
                current_runs.c.subject_id.is_(None),
                current_runs.c.state.in_((RunState.FAILED, RunState.ORPHANED)),
                select(Run.id)
                .where(
                    Run.kind == current_runs.c.kind,
                    Run.account_id == current_runs.c.account_id,
                    tuple_(Run.created_at, Run.id)
                    > tuple_(current_runs.c.created_at, current_runs.c.run_id),
                    Run.state == RunState.FINISHED,
                )
                .exists(),
            ),
        )
        .subquery()
    )
    # A crash leaves a run with no failure of its own. The error of its last agent call
    # is then the reason, as ``Run.failure_message`` says.
    last_error = case((ranked_runs.c.state == RunState.FAILED, AgentCall.last_error))
    failure = func.coalesce(func.nullif(ranked_runs.c.failure, ""), last_error)
    previews = (
        select(
            ranked_runs.c.section,
            ranked_runs.c.total,
            ranked_runs.c.run_id.label("run"),
            ranked_runs.c.kind,
            ranked_runs.c.state,
            ranked_runs.c.subject_type,
            ranked_runs.c.subject_id,
            func.left(ranked_runs.c.subject_key, 240).label("subject_key"),
            ranked_runs.c.updated_at,
            ranked_runs.c.input_requested_at.label("parked_at"),
            ranked_runs.c.request_label,
            func.left(Artifact.title, 240).label("artifact_title"),
            ranked_runs.c.presentation,
            ranked_runs.c.request_url,
            func.left(failure, 2048).label("failure"),
        )
        .outerjoin(AgentCall, AgentCall.id == ranked_runs.c.latest_call_id)
        .outerjoin(Artifact, Artifact.agent_call_id == ranked_runs.c.latest_call_id)
        .where(ranked_runs.c.position <= PREVIEW_SIZE)
        .order_by(ranked_runs.c.section, ranked_runs.c.position)
    )
    history = select(
        func.max(Event.created_at)
        .filter(Event.type == "workflow.finished")
        .label("last_finished_at"),
        func.max(Event.created_at).filter(Event.type == "workflow.failed").label("last_failed_at"),
    ).where(
        Event.payload["kind"].as_string().in_(list(owners)),
        Event.type.in_(("workflow.finished", "workflow.failed")),
        Event.payload["run"].as_string().in_(select(Run.id).where(Run.is_owned_by(account))),
    )
    sections = {
        name: DashboardSection(total=0, rows=[]) for name in ("needs_you", "running", "failed")
    }
    for name, group in groupby((await session.execute(previews)).all(), key=attrgetter("section")):
        preview = list(group)
        sections[name] = DashboardSection(
            total=preview[0].total,
            rows=[
                DashboardRun.model_validate({**row._mapping, "app": owners[row.kind]})
                for row in preview
            ],
        )
    times = (await session.execute(history)).one()
    return DashboardOverview(
        **sections,
        questions=questions,
        last_finished_at=times.last_finished_at,
        last_failed_at=times.last_failed_at,
    )


@router.get("/schedules", response_model=DashboardSchedules)
async def list_current_schedules(
    request: Request,
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
) -> DashboardSchedules:
    """The configured cadence and the recorded invocations of each schedule, not the
    health of the scheduler. The poll of a watcher is not in the list."""
    response.headers["Cache-Control"] = "no-store"
    timezone = get_settings().timezone
    usable = [
        workflow for app in await account.list_usable_apps() for workflow in app.workflows.all()
    ]
    declared = [
        workflow
        for workflow in [*usable, *workflow_registry.all()]
        if workflow.every and "watcher" not in vars(workflow)
    ]
    schedules = await Schedule.list_for_account(session, account.id)
    rooms = await Channel.list_room_names([schedule.conversation for schedule in schedules])
    states = await Schedule.list_enabled(schedules)
    history = await session.execute(
        latest_invocations(
            [workflow.kind for workflow in declared]
            + [schedule.schedule_name for schedule in schedules],
            limit=8,
        )
    )
    runs = {
        name: [ScheduledRun.model_validate(row) for row in group]
        for name, group in groupby(history.all(), key=attrgetter("schedule_name"))
    }
    now = datetime.now(ZoneInfo(timezone))
    rows = []
    for workflow in declared:
        cron = await workflow.get_schedule(session)
        is_enabled = await workflow.has_enabled_schedule(session)
        next_run_at = None
        if cron and is_enabled:
            with contextlib.suppress(CroniterBadDateError):
                next_run_at = croniter(cron, now, second_at_beginning=True).get_next(datetime)
        rows.append(
            DashboardSchedule(
                app=workflow.app,
                kind=workflow.kind,
                cron=cron,
                default_cron=workflow.every,
                enabled=is_enabled,
                timezone=timezone,
                next_run_at=next_run_at,
                runs=runs.get(workflow.kind, []),
            )
        )
    return DashboardSchedules(
        rows=rows,
        schedules=[
            {
                **ScheduleResponse.model_validate(schedule).model_dump(),
                "agent": schedule.conversation.agent.name if schedule.conversation.agent else None,
                "channel": schedule.conversation.channel_title,
                "timezone": schedule.account.local_timezone,
                **get_details(schedule, account, request.app.state.tool_parameters),
                "room": rooms.get(schedule.conversation_id),
                "next_run_at": schedule.next_run_at if states[schedule.schedule_name] else None,
                "is_enabled": states[schedule.schedule_name],
                "runs": runs.get(schedule.schedule_name, []),
            }
            for schedule in schedules
        ],
        reminders=[
            DashboardReminder.model_validate(reminder)
            for reminder in await Reminder.list_for_account(session, account.id)
        ],
    )


@router.post(
    "/schedules/{kind}/run",
    status_code=202,
    dependencies=[Depends(require_schedule_access)],
)
async def run_schedule(kind: str) -> dict[str, str | None]:
    workflow = get_workflow(kind)
    if not workflow or not workflow.every:
        raise HTTPException(404, "The schedule does not exist. Select a declared schedule.")
    try:
        tick = await trigger_schedule(kind)
    except ScheduleUnavailable as error:
        raise HTTPException(503, str(error)) from error
    if workflow.dispatch:
        # dispatch() starts the runs. The tick is none of them.
        return {"run": None}
    return {"run": tick}
