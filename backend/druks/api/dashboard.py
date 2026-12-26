import contextlib
from datetime import datetime
from itertools import groupby
from operator import attrgetter
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.schemas import (
    DashboardReminder,
    DashboardSchedule,
    DashboardSchedules,
    ScheduledRun,
)
from druks.chat.channels.base import Channel
from druks.chat.models import Reminder
from druks.durable.dbos_state import latest_invocations
from druks.durable.engine import trigger_schedule
from druks.durable.exceptions import ScheduleUnavailable
from druks.registry import get_workflow, workflow_registry
from druks.schedules.models import Schedule
from druks.schedules.schemas import ScheduleResponse
from druks.schedules.service import get_details
from druks.settings import get_settings
from druks.teams.dependencies import require_schedule_access

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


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
        if workflow.every and not workflow.watcher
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
