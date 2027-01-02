import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.dependencies import current_admin_account, current_session_account
from druks.accounts.models import Account
from druks.agents import schemas
from druks.agents.models import Agent, AgentChannel
from druks.api.dependencies import SessionDep
from druks.catalog import Catalog
from druks.chat import service as chat_service
from druks.chat.channels.base import Channel
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.channels.whatsapp.services import Waha
from druks.chat.enums import BotAccess, ConversationSource
from druks.chat.models import Conversation
from druks.chat.schemas import ConversationDetailResponse
from druks.chat.workflows import DraftAgent, ImproveInstructions, RunTask
from druks.durable import engine
from druks.durable.enums import FailureKind, RunState
from druks.durable.exceptions import WorkflowError
from druks.durable.models import Run
from druks.durable.schemas import RunResponse
from druks.exceptions import PermissionDenied, ValidationError
from druks.files import File
from druks.files.routes import get_file
from druks.harnesses.exceptions import HarnessError
from druks.harnesses.models import ProviderCatalog
from druks.manifests.workflow_pages import first_line
from druks.registry import channel_registry
from druks.schedules import service as schedule_service
from druks.schedules.constants import TASK_TOOL
from druks.schedules.models import Schedule
from druks.schedules.schemas import AgentScheduleListResponse, AgentScheduleResponse
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.sign_ins import list_sign_ins

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/agents", tags=["agents"])
media_router = APIRouter(prefix="/media", tags=["media"])


@router.get("/previews/{agent_id}", response_model=ConversationDetailResponse | None)
async def get_agent_preview(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> Conversation | None:
    conversation = await Agent.get_preview(session, account, agent_id)
    if conversation:
        await session.refresh(conversation, ["messages", "cost_usd"])
    return conversation


@router.delete("/previews/{agent_id}", status_code=204)
async def delete_agent_preview(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    conversation = await Agent.get_preview(session, account, agent_id)
    if conversation:
        await conversation.agent.delete()
        await session.commit()
        await chat_service.release_sandboxes(session, account.id, scoped_to=conversation.scoped_to)


@router.post("/previews", response_model=ConversationDetailResponse)
@router.post("/previews/{agent_id}", response_model=ConversationDetailResponse)
async def preview_agent(
    session: SessionDep,
    draft: schemas.AgentPreviewRequest,
    agent_id: str | None = None,
    body: str = Body(""),
    start_over: bool = Body(False, alias="startOver"),
    account: Account = Depends(current_session_account),
) -> Conversation:
    conversation = await Agent.save_draft(
        session, editor=account, agent_id=agent_id, start_over=start_over, **draft.model_dump()
    )
    if await conversation.get_unanswered_message(session):
        raise HTTPException(409, "The agent is answering. Stop it or wait before sending again.")
    if body.strip():
        await conversation.create_message(session, body)
    await session.commit()
    if body.strip():
        await engine.start_workflow(chat_service.deliver, conversation.id)
    await session.refresh(
        conversation,
        ["messages", "message_count", "active_message_id", "last_message_at", "cost_usd"],
    )
    return conversation


async def require_agent_editor(
    request: Request, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    """The caller must be the agent's owner or an admin. An agent the caller cannot see
    answers 404."""
    agent = await Agent.get_for_account(session, request.path_params["agent_id"], account)
    if not account.can_edit(agent):
        raise PermissionDenied("Only the agent's owner or an admin can change it.")


async def get_agent_row(session: AsyncSession, agent: Agent) -> dict:
    """The agent as a form edits it. A channel names only the guest apps that are installed."""
    catalog = await Catalog.current(session)
    row = schemas.AgentResponse.model_validate(agent).model_dump()
    for channel, shown in zip(agent.channels, row["channels"], strict=True):
        shown["guest_apps"] = [app.name for app in channel.list_installed_guest_apps(catalog)]
    return row


@router.get("", response_model=list[schemas.AgentListResponse], response_model_by_alias=True)
async def list_agents(
    session: SessionDep, account: Account = Depends(current_session_account)
) -> list[dict]:
    return await list_agent_details(
        session, await Agent.list_for_account(session, account), account
    )


async def list_agent_details(
    session: AsyncSession,
    agents: list[Agent],
    account: Account,
    *,
    include_public_billing: bool = False,
) -> list[dict]:
    since = datetime.now(UTC) - timedelta(days=7)
    usable_workflows = await account.list_usable_workflows()
    activity = await Agent.list_activity(session, agents, workflows=usable_workflows, since=since)
    workflows = await Agent.list_workflows(session, agents, workflows=usable_workflows)
    parent_ids_by_agent = await Agent.list_parents(session)
    owners = {
        owner.id: owner
        for owner in await session.scalars(
            select(Account).where(
                Account.id.in_([agent.owner_id for agent in agents if agent.owner_id])
            )
        )
    }
    labels = {}
    for provider in await ProviderCatalog.list_all(session, account):
        labels.update({model["id"]: model["label"] for model in provider.models})
    channels = [channel for agent in agents for channel in agent.channels]
    rooms = {}
    if any(channel.room_id for channel in channels):
        try:
            rooms = await SlackChannel.list_channel_names()
        except ServiceNotConnectedError:
            pass
        except Exception:
            logger.warning("Could not read the agents' Slack channel names", exc_info=True)
    numbers = dict(
        # A number that is relinking has none until its phone scans again.
        (
            await session.execute(
                select(VaultSecret.id, VaultSecret.identity["number"].astext).where(
                    VaultSecret.id.in_([channel.connection_id for channel in channels])
                )
            )
        ).all()
    )
    rows = []
    for agent in agents:
        billing = None
        if agent.is_private or include_public_billing:
            try:
                billing = await agent.get_billing(session)
            except (HarnessError, ValidationError):
                logger.warning("Could not read the agent's billing: %s", agent.id, exc_info=True)
        row = await get_agent_row(session, agent)
        for channel in row["channels"]:
            if room_id := channel["room_id"]:
                channel["name"] = f"#{rooms.get(room_id) or room_id}"
            elif connection_id := channel["connection_id"]:
                channel["name"] = numbers[connection_id] or connection_id
            else:
                channel["name"] = None
        room = agent.get_channel(ConversationSource.SLACK)
        rows.append(
            {
                **row,
                "parent_id": parent_ids_by_agent.get(agent.id),
                "owner": owners[agent.owner_id] if agent.owner_id else None,
                "model_label": labels.get(agent.model, agent.model.partition("/")[2]),
                "activity": activity[agent.id],
                "billing": billing,
                "channel_name": rooms.get(room.room_id) if room else None,
                "workflows": [
                    {"kind": workflow.kind, "agent": workflow.manifest.agent}
                    for workflow in workflows[agent.id]
                ],
            }
        )
    return rows


@router.post(
    "", status_code=201, response_model=schemas.AgentResponse, response_model_by_alias=True
)
async def create_agent(
    session: SessionDep,
    body: schemas.AgentRequest,
    account: Account = Depends(current_session_account),
) -> dict:
    await check_channels(session, body, account)
    agent = await Agent.create(session, owner=account, **body.model_dump())
    return await get_agent_row(session, agent)


@router.post(
    "/draft",
    response_model=schemas.AgentDraft,
    response_model_by_alias=True,
    dependencies=[Depends(current_session_account)],
)
async def draft_agent_from_prompt(
    session: SessionDep,
    prompt: schemas.NonBlank = Body(...),
    harness: str = Body(...),
    model: str = Body(...),
    is_private: bool = Body(..., alias="isPrivate"),
) -> dict:
    run_id = await DraftAgent.start(
        subject=None, prompt=prompt, harness=harness, model=model, is_private=is_private
    )
    return await wait_for_answer(session, run_id, refusal="Could not draft the agent")


@router.post("/improve-instructions", dependencies=[Depends(current_session_account)])
async def improve_agent_instructions(
    session: SessionDep, instructions: str = Body(..., embed=True)
) -> dict[str, str]:
    if not instructions.strip():
        raise ValidationError("The instructions are empty. Write instructions first.")
    run_id = await ImproveInstructions.start(subject=None, instructions=instructions)
    improved = await wait_for_answer(session, run_id, refusal="Could not improve the instructions")
    return {"instructions": improved}


async def wait_for_answer(session: AsyncSession, run_id: str, *, refusal: str) -> JsonValue:
    """What the run ``run_id``, which this request started, returned. ``refusal`` starts the
    reason that the person reads when the agent call failed."""
    # The run enters the queue when the request's transaction commits.
    await session.commit()
    run = await Run.wait_for_end(session, run_id)
    if run.failure_kind == FailureKind.HARNESS:
        raise ValidationError(f"{refusal}: {run.failure}")
    if run.failure_kind == FailureKind.FATAL:
        raise ValidationError(run.failure)
    if run.state != RunState.FINISHED:
        raise WorkflowError(f"The run {run.id} is {run.state}, so it has no answer.")
    return run.result


async def check_channels(
    session: AsyncSession,
    body: schemas.AgentRequest | schemas.AgentUpdateRequest,
    account: Account,
    agent: Agent | None = None,
) -> None:
    """Check each address that the save gives the agent. An address that the agent keeps
    saves as it is: the bot can have left the room since."""
    if account.is_admin and not body.is_private:
        for channel in body.channels:
            saved = agent and agent.get_channel(channel.source)
            address = channel.room_id or channel.connection_id
            is_new = address and not (saved and saved.address == address)
            if is_new and channel.source == ConversationSource.SLACK:
                if address not in [room["id"] for room in await SlackChannel.list_rooms()]:
                    raise ValidationError(
                        f"The bot is not in {address}. Invite it to the channel first."
                    )
            elif is_new and channel.source == ConversationSource.WHATSAPP:
                connection = await Waha.get_session(session, address)
                catalog = await Catalog.current(session)
                if (
                    not connection
                    or not connection.is_live
                    or catalog.get_bot(connection.identity["app"]).access != BotAccess.PUBLIC
                ):
                    raise ValidationError(
                        f"{address} is not the number of a public Bot. Choose a public Bot's "
                        "number."
                    )


@router.get("/billing", response_model=schemas.AgentBillingResponse, response_model_by_alias=True)
async def get_agent_billing(
    session: SessionDep,
    harness: str,
    model: str,
    is_private: bool = Query(alias="isPrivate"),
    owner_id: str | None = Query(None, alias="ownerId", min_length=1),
    account: Account = Depends(current_session_account),
) -> dict:
    agent = Agent(harness=harness, model=model, is_private=is_private, owner_id=owner_id)
    await Agent.check_access(session, owner_id=owner_id, is_private=is_private)
    if is_private and not account.can_edit(agent):
        raise PermissionDenied("Only an admin can read another owner's plan.")
    try:
        return await agent.get_billing(session)
    except HarnessError as error:
        raise ValidationError(str(error)) from error


@router.get(
    "/services",
    response_model=list[schemas.AgentServiceResponse],
    response_model_by_alias=True,
)
async def list_agent_services(
    session: SessionDep, account: Account = Depends(current_session_account)
) -> list[dict]:
    """Each service and MCP server that an agent can list, with the caller's sign-in."""
    return await list_sign_ins(session, account)


@router.get(
    "/guest-apps",
    response_model=list[schemas.GuestAppResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def list_guest_apps(session: SessionDep) -> list[dict]:
    apps = AgentChannel.list_guest_apps(await Catalog.current(session))
    return [{"name": app.name, "title": app.title} for app in apps]


@router.get(
    "/rooms",
    response_model=list[schemas.AgentRoomResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def list_agent_rooms(session: SessionDep) -> list[dict]:
    try:
        rooms = await SlackChannel.list_rooms()
    except ServiceNotConnectedError:
        return []
    agents = {
        agent.room_id: agent
        for agent in await session.execute(
            select(AgentChannel.room_id, Agent.id, Agent.name)
            .join(Agent.channels)
            .where(Agent.is_active, AgentChannel.room_id.in_([room["id"] for room in rooms]))
        )
    }
    return [
        {
            "id": room["id"],
            "name": room["name"],
            "agent_id": agents[room["id"]].id if room["id"] in agents else None,
            "agent_name": agents[room["id"]].name if room["id"] in agents else None,
        }
        for room in rooms
    ]


@router.get(
    "/{agent_id}/usage",
    response_model=schemas.AgentUsageResponse,
    response_model_by_alias=True,
    dependencies=[Depends(require_agent_editor)],
)
async def get_agent_usage(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> dict:
    agent = await Agent.get_for_account(session, agent_id, account)
    usage = await agent.get_usage(session, account)
    channel = agent.get_channel(ConversationSource.SLACK)
    room_id = channel.room_id if channel else None
    channel_name = room_id
    if room_id:
        try:
            rooms = await SlackChannel.list_rooms()
            channel_name = next((room["name"] for room in rooms if room["id"] == room_id), room_id)
        except Exception:
            logger.warning("Could not read the agent's Slack channel name", exc_info=True)
    return {**usage, "channel_id": room_id, "channel_name": channel_name}


@router.get("/{agent_id}", response_model=schemas.AgentListResponse, response_model_by_alias=True)
async def get_agent(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> dict:
    agent = await Agent.get_for_account(session, agent_id, account)
    [details] = await list_agent_details(session, [agent], account, include_public_billing=True)
    return details


@router.get(
    "/{agent_id}/waiting",
    response_model=list[schemas.AgentRunResponse],
    response_model_by_alias=True,
)
async def list_agent_waiting_runs(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> list[dict]:
    agent = await Agent.get_for_account(session, agent_id, account)
    runs = await Run.list_for_agent(
        session,
        agent.id,
        account=account,
        workflows=await account.list_workflow_names(),
        waiting=True,
    )
    conversations = {
        conversation.id: conversation
        for conversation in await session.scalars(
            select(Conversation).where(Conversation.id.in_([row.conversation_id for row in runs]))
        )
    }
    rooms = await Channel.list_room_names(list(conversations.values()))
    crons = {
        schedule.id: schedule.cron
        for schedule in await session.scalars(
            select(Schedule).where(
                Schedule.is_active, Schedule.id.in_([run.schedule_id for run in runs])
            )
        )
    }
    tasks = RunTask.list_tasks(runs)
    catalog = await Catalog.current(session)
    return [
        {
            **RunResponse.from_run(run, catalog.workflows[run.kind]).model_dump(),
            **tasks.get(run.id, {}),
            "channel": conversations[run.conversation_id].channel_title,
            "room": rooms.get(run.conversation_id),
            "schedule_id": run.schedule_id,
            "schedule_cron": crons.get(run.schedule_id),
        }
        for run in runs
    ]


@router.get("/{agent_id}/conversations", response_model=list[schemas.AgentChatResponse])
async def list_agent_conversations(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> list[dict]:
    agent = await Agent.get_for_account(session, agent_id, account)
    chats = await Conversation.list_for_agent(session, account.id, agent.id)
    for chat in chats:
        channel = channel_registry.get(chat["source"])
        chat["channel"] = channel.service.title if channel else None
        if reply := chat["reply"]:
            chat["reply"] = first_line(reply.answer)
    return chats


@router.post("/{agent_id}/schedules", status_code=201)
async def create_agent_schedule(
    agent_id: str,
    session: SessionDep,
    task: schemas.NonBlank = Body(...),
    for_each: list[schemas.NonBlank] = Body(...),
    cron: str = Body(...),
    room: str | None = Body(None),
    account: Account = Depends(current_session_account),
) -> dict[str, str]:
    agent = await Agent.get_for_account(session, agent_id, account)
    if room:
        channel = schedule_service.get_room_channel()
        found_room = await channel.check_room(session, account_id=account.id, room=room)
        destination = {"source": channel.name, "room_id": found_room["id"]}
    else:
        conversation = await session.scalar(Conversation.current_for_agent(account.id, agent.id))
        if not conversation:
            conversation = await Conversation.create(
                session, account_id=account.id, agent_id=agent.id
            )
            conversation.title = f"Schedule reports from {agent.name}"
        destination = {"conversation_id": conversation.id}
    tools = (await Catalog.current(session)).tools
    schedule = await Schedule.create(
        session,
        account=account,
        agent_id=agent.id,
        **destination,
        tool=TASK_TOOL,
        arguments={"task": task},
        for_each=[{"item": item} for item in for_each],
        cron=cron,
        tool_names=tools,
    )
    schedule.check_calls(tools[TASK_TOOL].parameters)
    await schedule_service.apply_schedule(schedule)
    await session.commit()
    return {"id": schedule.id}


@router.get(
    "/{agent_id}/schedules",
    response_model=list[AgentScheduleListResponse],
    response_model_by_alias=True,
)
async def list_agent_schedules(
    agent_id: str,
    session: SessionDep,
    account: Account = Depends(current_session_account),
) -> list[dict]:
    agent = await Agent.get_for_account(session, agent_id, account)
    catalog = await Catalog.current(session)
    usable_tools = await schedule_service.list_usable_tools(session, account)
    schedules = [
        schedule
        for schedule in await Schedule.list_for_agent(session, agent.id)
        if schedule.tool in usable_tools
    ]
    states = await Schedule.list_enabled(schedules)
    rooms = await schedule_service.list_room_names(schedules)
    readable_schedules = [
        schedule for schedule in schedules if schedule_service.can_read_calls(schedule, account)
    ]
    latest_results = await schedule_service.list_latest_item_results(
        session, account, readable_schedules
    )
    rows = []
    for schedule in schedules:
        conversation_id = None
        if schedule.account_id == account.id:
            conversation_id = schedule.conversation_id
        rows.append(
            {
                **AgentScheduleResponse.model_validate(schedule).model_dump(),
                **schedule_service.get_details(schedule, account, catalog),
                "conversation_id": conversation_id,
                "results": latest_results.get(schedule.id, []),
                "next_run_at": schedule.next_run_at if states[schedule.schedule_name] else None,
                "is_enabled": states[schedule.schedule_name],
                "room": rooms.get(schedule.id),
            }
        )
    return rows


@router.patch(
    "/{agent_id}",
    response_model=schemas.AgentResponse,
    response_model_by_alias=True,
    dependencies=[Depends(require_agent_editor)],
)
async def update_agent(
    agent_id: str,
    session: SessionDep,
    body: schemas.AgentUpdateRequest,
    account: Account = Depends(current_session_account),
) -> dict:
    agent = await Agent.get_for_account(session, agent_id, account)
    await check_channels(session, body, account, agent)
    # ``exclude_unset`` would also drop what a channel in the body leaves out.
    changes = body.model_dump(include=body.model_fields_set)
    await agent.update(session, editor=account, **changes)
    parent_ids_by_agent = await Agent.list_parents(session)
    return {
        **await get_agent_row(session, agent),
        "parent_id": parent_ids_by_agent.get(agent.id),
    }


@router.delete("/{agent_id}", status_code=204, dependencies=[Depends(require_agent_editor)])
async def delete_agent(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    agent = await Agent.get_for_account(session, agent_id, account)
    await agent.delete(editor=account)


@media_router.get("/{file_id}")
async def get_picture(session: SessionDep, file_id: str, request: Request) -> Response:
    """A channel's servers fetch an agent's picture at a public address, with no sign-in.
    Only a file that is an agent's picture answers here."""
    if not await session.scalar(
        select(Agent.id).where(Agent.is_active, Agent.picture == File(id=file_id))
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Picture not found.")
    return await get_file(session, file_id, request)
