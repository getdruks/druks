import contextlib
from collections import Counter, defaultdict
from datetime import datetime
from itertools import groupby
from operator import attrgetter
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import case, func, null, select, union_all

from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.schemas import (
    DashboardReminder,
    DashboardSchedule,
    DashboardSchedules,
    DashboardWaitingCounts,
    InboxChatQuestion,
    InboxItem,
    InboxNotice,
    InboxWorkflowQuestion,
    ScheduledRun,
)
from druks.chat.channels.base import Channel
from druks.chat.models import Message, Reminder
from druks.durable.dbos_state import latest_invocations
from druks.durable.engine import trigger_schedule
from druks.durable.enums import RunState
from druks.durable.exceptions import ScheduleUnavailable
from druks.durable.models import Artifact, Run
from druks.manifests.pages import get_rows_by_identity, list_page_count_queries, list_parent_links
from druks.notifications.models import Notification
from druks.registry import get_workflow, iter_apps, workflow_registry
from druks.schedules.models import Schedule
from druks.schedules.schemas import ScheduleResponse
from druks.schedules.service import get_details
from druks.settings import get_settings
from druks.teams.dependencies import require_schedule_access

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
    # Inbox counts every question for the caller, even on a row the caller cannot see.
    counts = [select(waiting.c.app, null().label("page"), func.count()).group_by(waiting.c.app)]
    # An App file gets its tile count from its pages. Each visible row counts once.
    for app in app_files.values():
        counts.extend(list_page_count_queries(app, waiting, account))
    question_count = (
        Message.select_open_questions(account.id)
        .order_by(None)
        .with_only_columns(func.count(Message.id))
    )
    notice_count = Notification.select_open_notices(account).with_only_columns(
        func.count(Notification.id)
    )
    personal = select(question_count.scalar_subquery() + notice_count.scalar_subquery())
    total = (await session.execute(personal)).scalar_one()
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

    return DashboardWaitingCounts(total=total, by_app=by_app, by_page=by_page)


@router.get("/inbox", response_model=list[InboxItem])
async def list_inbox_items(
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
) -> list[InboxItem]:
    response.headers["Cache-Control"] = "no-store"
    workflows = {workflow.kind: workflow for workflow in await account.list_usable_workflows()}
    current = Run.get_dashboard_runs(account, list(workflows))
    unread = (
        select(Notification.id)
        .where(
            Notification.account_id == account.id,
            Notification.reason == "gate.parked",
            Notification.run_id == current.c.run_id,
            Notification.run_parked_at == current.c.input_requested_at,
            Notification.read_at.is_(None),
        )
        .order_by(Notification.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    waiting = (
        select(
            current.c.run_id,
            current.c.kind,
            current.c.input_requested_at,
            func.coalesce(current.c.request_label, "Review: " + Artifact.title, "Review").label(
                "question"
            ),
            current.c.subject_type,
            current.c.subject_id,
            current.c.subject_key,
            unread.label("unread_notification"),
        )
        .outerjoin(Artifact, Artifact.agent_call_id == current.c.latest_call_id)
        .where(current.c.state == RunState.PARKED)
        .order_by(current.c.run_id.desc())
    )
    by_app = defaultdict(list)
    for run in await session.execute(waiting):
        by_app[workflows[run.kind].app].append(run)

    app_files = {app.name: app for app in iter_apps() if app.has_app_file}
    items: list[InboxItem] = []
    for name, runs in by_app.items():
        app = app_files.get(name)
        rows = {}
        if app:
            identities = [(run.subject_type, run.subject_id) for run in runs if run.subject_id]
            rows = await get_rows_by_identity(app, identities, account)

        for run in runs:
            workflow = workflows[run.kind]
            title = run.subject_key
            subject_id = run.subject_id
            parents = []
            if app and subject_id:
                # The row can change or disappear while its workflow waits.
                if row := rows.get((run.subject_type, subject_id)):
                    title = row.key
                    parents = await list_parent_links(app, row)
                else:
                    title = None
                    subject_id = None
            items.append(
                InboxWorkflowQuestion.model_validate(
                    {
                        "run": run.run_id,
                        "app": name,
                        "asked_at": run.input_requested_at,
                        "unread_notification": run.unread_notification,
                        "title": title or workflow.get_label(),
                        "question": run.question,
                        "subject_type": run.subject_type if subject_id else None,
                        "subject_id": subject_id,
                        "subject_label": workflow.get_subject_label() if subject_id else None,
                        "parents": parents,
                    }
                )
            )

    chats = Message.select_open_questions(account.id).with_only_columns(
        Message.id,
        Message.conversation_id.label("conversation"),
        Message.created_at.label("asked_at"),
        Message.question["question"].as_string().label("title"),
    )
    items.extend(InboxChatQuestion.model_validate(row) for row in await session.execute(chats))
    notices = Notification.select_open_notices(account).with_only_columns(
        Notification.id,
        Notification.created_at.label("asked_at"),
        case((Notification.read_at.is_(None), Notification.id)).label("unread_notification"),
        Notification.reason,
        Notification.body,
        Notification.login_name,
        Notification.login_expires_at,
        Notification.profile_id,
    )
    items.extend(InboxNotice.model_validate(row) for row in await session.execute(notices))
    return sorted(items, key=attrgetter("asked_at"), reverse=True)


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
