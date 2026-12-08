import asyncio
from typing import Annotated

from dbos import DBOS
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Request

from druks.accounts.context import current_conversation_id
from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.apps.schemas import Operation
from druks.chat.dependencies import require_regular_conversation
from druks.chat.models import Conversation
from druks.exceptions import PermissionDenied
from druks.registry import channel_registry

from .models import Schedule
from .schemas import ScheduleListResponse, ScheduleResponse
from .service import apply_schedule

router = APIRouter(prefix="/api/schedules", tags=["schedules"])


async def require_schedule_stopper(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> None:
    """The caller must be the schedule's owner or an admin. The route itself answers a
    request for an unknown schedule."""
    schedule = await Schedule.get_or_none(session, request.path_params["schedule_id"])
    if schedule and not account.can_stop(schedule):
        raise PermissionDenied(
            "Only the schedule's owner or an admin can pause, resume, or stop it."
        )


async def _schedule_rows(schedules: list[Schedule]) -> list[dict]:
    # DBOS holds whether a schedule runs, and only a schedule that runs has a next time.
    states = await Schedule.list_enabled(schedules)
    return [
        {
            **ScheduleResponse.model_validate(schedule).model_dump(),
            "next_run_at": schedule.next_run_at if states[schedule.schedule_name] else None,
            "is_enabled": states[schedule.schedule_name],
        }
        for schedule in schedules
    ]


@router.post(
    "",
    operation_id="create_schedule",
    dependencies=[Depends(require_regular_conversation)],
    status_code=201,
    tags=["agent"],
    response_model=ScheduleListResponse,
    response_model_by_alias=True,
)
async def create_schedule(
    request: Request,
    session: SessionDep,
    tool: Annotated[str, Body(description="The name of one of your tools to call.")],
    arguments: Annotated[
        dict,
        Body(description="The tool's arguments, the same at every call. Give {} for none."),
    ],
    cron: Annotated[str, Body(description="A cron for when to call, local time.")],
    room: Annotated[
        str,
        Body(
            description="A room where its runs report, as the person named it. Leave it "
            "out to report in this chat."
        ),
    ] = "",
    account: Account = Depends(current_account),
) -> dict:
    """Call one of your tools again and again on a cron, as the person in this chat. For
    example, schedule a tool that starts a run. When none of your tools does the task,
    schedule chat_run_task with the task in words. Each call goes through the same
    checks as when you call the tool. Its runs report to this chat. With room, they
    report at the top of that room, where everyone in it reads them. The bot and the person
    must both be members of the room. Local time is the timezone that each turn opens
    with. The answer's nextRunAt is local. Tell the person that time as it is. When Druks
    refuses the time, ask the person rather than guess."""
    conversation_id = current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(422, "This call comes from no chat. Make a schedule from a chat.")
    conversation = await Conversation.get_or_none(session, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    if room:
        (channel,) = [channel for channel in channel_registry.all() if channel.has_room_messaging]
        conversation = await channel.create_room_conversation(
            session, conversation.account_id, room=room, agent_id=conversation.agent_id
        )
        conversation_id = conversation.id
    schedule = await Schedule.create(
        session,
        account=account,
        conversation_id=conversation_id,
        tool=tool,
        arguments=arguments,
        cron=cron,
        tool_names=request.app.state.agent_tools.values(),
    )
    await apply_schedule(schedule)
    await session.commit()
    await session.refresh(schedule)
    [row] = await _schedule_rows([schedule])
    return row


@router.get(
    "",
    operation_id="list_schedules",
    tags=["agent"],
    response_model=list[ScheduleListResponse],
    response_model_by_alias=True,
)
async def list_schedules(
    session: SessionDep, account: Account = Depends(current_account)
) -> list[dict]:
    """Your schedules, newest first: each one's conversation, tool, arguments, cron, and
    whether it is enabled. Only an enabled schedule has a next time."""
    return await _schedule_rows(await Schedule.list_for_account(session, account.id))


@router.put(
    "/{schedule_id}",
    operation_id="change_schedule",
    dependencies=[Depends(require_regular_conversation)],
    tags=["agent"],
    response_model=ScheduleListResponse,
    response_model_by_alias=True,
)
async def change_schedule(
    request: Request,
    session: SessionDep,
    schedule_id: Annotated[str, Path(description="A schedule from list_schedules.")],
    tool: Annotated[str, Body(description="The name of one of your tools to call.")],
    arguments: Annotated[
        dict,
        Body(description="The tool's arguments, the same at every call. Give {} for none."),
    ],
    cron: Annotated[str, Body(description="A cron for when to call, local time.")],
    account: Account = Depends(current_account),
) -> dict:
    """Change one of your schedules. Give all three: the tool, its arguments, and the cron.
    They replace the old ones."""
    # The row lock makes a delete wait until this change has applied its DBOS schedule.
    schedule = await Schedule.get_for_account(session, schedule_id, account.id, for_update=True)
    if not schedule:
        raise HTTPException(404, "Schedule not found. Choose one from list_schedules.")
    schedule.change(
        tool=tool,
        arguments=arguments,
        cron=cron,
        tool_names=request.app.state.agent_tools.values(),
    )
    await apply_schedule(schedule)
    await session.commit()
    await session.refresh(schedule)
    [row] = await _schedule_rows([schedule])
    return row


@router.delete(
    "/{schedule_id}",
    operation_id="stop_schedule",
    status_code=204,
    tags=["agent"],
    dependencies=[Depends(require_schedule_stopper)],
)
async def stop_schedule(
    session: SessionDep,
    schedule_id: Annotated[str, Path(description="A schedule from list_schedules.")],
) -> None:
    """Stop one of your schedules. The runs its calls already started go on."""
    schedule = await Schedule.get_or_none(session, schedule_id)
    if not schedule:
        raise HTTPException(404, "Schedule not found. Choose one from list_schedules.")
    await schedule.delete()
    await session.commit()


@router.patch(
    "/{schedule_id}",
    operation_id="pause_schedule",
    dependencies=[Depends(current_session_account), Depends(require_schedule_stopper)],
)
async def set_schedule_enabled(
    session: SessionDep,
    schedule_id: str,
    is_enabled: bool = Body(..., embed=True, alias="isEnabled"),
) -> dict[str, bool]:
    schedule = await Schedule.get_or_none(session, schedule_id)
    if not schedule:
        raise HTTPException(404, "Schedule not found. Reload the page.")
    if not await DBOS.get_schedule_async(schedule.schedule_name):
        raise HTTPException(
            409, "The schedule is missing from DBOS. Delete it and create it again in Chat."
        )
    action = DBOS.resume_schedule if is_enabled else DBOS.pause_schedule
    await asyncio.to_thread(action, schedule.schedule_name)
    return {"isEnabled": is_enabled}


def list_operations() -> dict[str, Operation]:
    """The routes that pause and stop a schedule, for the pages that list schedules. An
    ``Action`` names an operation of its page's app, so such an app adds these."""
    return {
        route.operation_id: Operation(
            id=route.operation_id, method=next(iter(route.methods)), path=route.path
        )
        for route in router.routes
        if route.operation_id in ("pause_schedule", "stop_schedule")
    }
