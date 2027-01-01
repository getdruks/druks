from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request

from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api.dependencies import SessionDep
from druks.chat.dependencies import current_conversation, require_regular_conversation
from druks.chat.models import Conversation
from druks.chat.service import check_start_confirmation
from druks.durable import engine
from druks.exceptions import PermissionDenied
from druks.notifications.schemas import ChannelResponse
from druks.services.exceptions import ServiceNotConnectedError

from . import service
from .models import Schedule
from .schemas import ScheduleListResponse, ScheduleResponse, ScheduleRunPage

PAGE_SIZE = 5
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
        Body(description="The arguments common to all calls. Give {} for none."),
    ],
    cron: Annotated[
        str,
        Body(
            description="A cron for when to call, in local time. Convert a time that the "
            "person gives in another timezone to local time."
        ),
    ],
    for_each: list[dict] = Body(
        [],
        description="One item for each call: the arguments that differ from call to call. "
        "Leave it out for one call. For chat_run_task, put the task in arguments and give "
        'each thing its own item, the first one too, such as {"item": "acme/api"}.',
    ),
    room: Annotated[
        str | None,
        Body(
            description="A room where its runs report, as the person named it. Leave it "
            "out to report in this chat."
        ),
    ] = None,
    account: Account = Depends(current_account),
    conversation: Conversation | None = Depends(current_conversation),
) -> dict:
    """Call one of your tools again and again on a cron, as the person in this chat. For
    example, schedule a tool that starts a run. When none of your tools does the task,
    schedule chat_run_task with the task in words. To do the same for several things, such
    as repositories or customers, make one schedule with an item for each thing in for_each.
    When one of the person's schedules already does it for another thing, add an item to that
    schedule with change_schedule, and make no second schedule. Each call goes through the
    same checks as when you call the tool. Its runs report to this chat. With room, each
    run is a thread in that room, under a card from Druks, and everyone in the room reads
    it. The bot and the person must both be members of the room. A chat_run_task run with
    nothing to report posts nothing. Local time is the timezone that each turn opens
    with. When the person gives the time in another timezone, convert it to local time
    for the cron. The answer's nextRunAt is local. Tell the person that time as it is,
    with the name of the local timezone. When Druks refuses the time, ask the person
    rather than guess."""
    if not conversation:
        raise HTTPException(422, "This call comes from no chat. Make a schedule from a chat.")
    destination = {"conversation_id": conversation.id}
    room_name = None
    if room:
        channel = service.get_room_channel()
        found_room = await channel.check_room(session, account_id=account.id, room=room)
        destination = {"source": channel.name, "room_id": found_room["id"]}
        room_name = f"#{found_room['name']}"
    schedule = await Schedule.create(
        session,
        account=account,
        agent_id=conversation.agent_id,
        **destination,
        tool=tool,
        arguments=arguments,
        for_each=for_each,
        cron=cron,
        tool_names=request.app.state.agent_tools.values(),
    )
    schedule.check_calls(request.app.state.tool_parameters[tool])
    await check_start_confirmation(
        session,
        conversation,
        question=service.get_start_question(schedule, title="Start this schedule?", room=room_name),
    )
    await service.apply_schedule(schedule)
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
    """Your schedules, newest first: each one's conversation, tool, arguments, for_each, cron, and
    whether it is enabled. Only an enabled schedule has a next time."""
    return await _schedule_rows(await Schedule.list_for_account(session, account.id))


@router.get("/rooms", response_model=list[ChannelResponse])
async def list_schedule_rooms(account: Account = Depends(current_session_account)) -> list[dict]:
    """The rooms where a schedule of the caller can report."""
    try:
        return await service.get_room_channel().list_rooms(account=account, members_only=True)
    except ServiceNotConnectedError:
        return []


@router.get("/{schedule_id}/runs", response_model=ScheduleRunPage)
async def list_schedule_runs(
    request: Request,
    session: SessionDep,
    schedule_id: str,
    index: int = Query(0, ge=0),
    before: str | None = None,
    account: Account = Depends(current_session_account),
) -> dict:
    """The results of the item at ``index``, newest first."""
    schedule = await Schedule.get_or_none(session, schedule_id)
    if (
        not schedule
        or not schedule.agent_id
        or not service.can_read_calls(schedule, account)
        or schedule.tool
        not in await service.list_usable_tools(account, request.app.state.tool_apps)
    ):
        raise HTTPException(404, "Schedule not found.")
    await Agent.get_for_account(session, schedule.agent_id, account)
    if index >= len(schedule.items):
        raise HTTPException(404, "The item is missing. Reload the page.")
    results = await schedule.list_item_results(
        session, account, schedule.items[index], limit=PAGE_SIZE + 1, before=before
    )
    page = results[:PAGE_SIZE]
    return {
        "runs": await service.add_result_texts(session, account, page),
        "next_cursor": page[-1]["id"] if len(results) > PAGE_SIZE else None,
    }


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
        Body(description="The arguments common to all calls. Give {} for none."),
    ],
    for_each: Annotated[
        list[dict],
        Body(
            description="One item for each call: the arguments that differ from call to call. "
            "Give [] for one call. When the task itself names the first thing, take it out "
            "of the task and give it an item."
        ),
    ],
    cron: Annotated[
        str,
        Body(
            description="A cron for when to call, in local time. Convert a time that the "
            "person gives in another timezone to local time."
        ),
    ],
    account: Account = Depends(current_account),
    conversation: Conversation | None = Depends(current_conversation),
) -> dict:
    """Change one of your schedules. Give all four: the tool, its arguments, its items,
    and the cron. They replace the old ones. To do the same for one more thing, give every
    item that list_schedules shows, and the new one."""
    # The row lock makes a delete wait until this change has applied its DBOS schedule.
    schedule = await Schedule.get_for_account(session, schedule_id, account.id, for_update=True)
    if not schedule:
        raise HTTPException(404, "Schedule not found. Choose one from list_schedules.")
    schedule.change(
        tool=tool,
        arguments=arguments,
        for_each=for_each,
        cron=cron,
        tool_names=request.app.state.agent_tools.values(),
    )
    schedule.check_calls(request.app.state.tool_parameters[tool])
    room_name = None
    if schedule.room_id:
        room_name = (await service.list_room_names([schedule]))[schedule.id]
    await check_start_confirmation(
        session,
        conversation,
        question=service.get_start_question(
            schedule, title="Start the changed schedule?", room=room_name
        ),
    )
    # DBOS keeps a paused schedule paused.
    await service.apply_schedule(schedule)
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
    if not await engine.get_schedule(schedule.schedule_name):
        raise HTTPException(
            409, "The schedule is missing from DBOS. Delete it and create it again in Chat."
        )
    if is_enabled:
        await engine.resume_schedule(schedule.schedule_name)
    else:
        await engine.pause_schedule(schedule.schedule_name)
    return {"isEnabled": is_enabled}
