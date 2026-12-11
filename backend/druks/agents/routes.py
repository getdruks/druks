import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from dbos import DBOS
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.dependencies import current_admin_account, current_session_account
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents import schemas
from druks.agents.models import Agent
from druks.api.dependencies import SessionDep
from druks.chat import service as chat_service
from druks.chat.channels.base import Channel
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.channels.whatsapp.services import Waha
from druks.chat.enums import BotAccess
from druks.chat.models import Conversation, Message
from druks.chat.schemas import ConversationDetailResponse
from druks.chat.workflows import DraftAgent, ImproveInstructions, RunTask
from druks.durable.models import Run
from druks.durable.schemas import RunResponse
from druks.exceptions import PermissionDenied, ValidationError
from druks.files import File
from druks.files.routes import get_file
from druks.harnesses.exceptions import HarnessError
from druks.harnesses.models import ProviderCatalog
from druks.registry import get_app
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
        await chat_service.release_sandbox(
            session, account.id, scoped_to=conversation.sandbox_scope
        )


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
        await DBOS.start_workflow_async(chat_service.deliver, conversation.id)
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
    activity = await Agent.list_activity(
        session,
        [agent.id for agent in agents],
        workflows=[workflow.kind for workflow in usable_workflows],
        since=since,
    )
    owners = {
        owner.id: owner
        for owner in await session.scalars(
            select(Account).where(Account.id.in_([agent.owner_id for agent in agents]))
        )
    }
    labels = {}
    for catalog in await ProviderCatalog.list_all(session):
        labels.update({model["id"]: model["label"] for model in catalog.models})
    channels = {}
    if any(agent.channel_id for agent in agents):
        try:
            channels = await SlackChannel.list_channel_names()
        except ServiceNotConnectedError:
            pass
        except Exception:
            logger.warning("Could not read the agents' Slack channel names", exc_info=True)
    numbers = {
        # A number that is relinking has none until its phone scans again.
        connection.id: connection.identity.get("number")
        for connection in await session.scalars(
            select(VaultSecret).where(
                VaultSecret.id.in_([agent.number_id for agent in agents if agent.number_id])
            )
        )
    }
    rows = []
    for agent in agents:
        billing = None
        if agent.is_private or include_public_billing:
            try:
                billing = await agent.get_billing(session)
            except (HarnessError, ValidationError):
                logger.warning("Could not read the agent's billing: %s", agent.id, exc_info=True)
        rows.append(
            {
                **schemas.AgentResponse.model_validate(agent).model_dump(),
                "owner": owners[agent.owner_id],
                "model_label": labels.get(agent.model, agent.model.partition("/")[2]),
                "activity": activity[agent.id],
                "billing": billing,
                "channel_name": channels.get(agent.channel_id),
                "number": numbers.get(agent.number_id),
                "workflows": [
                    workflow.kind
                    for workflow in usable_workflows
                    # Only the workflow of a manifest file names an agent.
                    if (manifest := vars(workflow).get("manifest")) and manifest.agent == agent.slug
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
) -> Agent:
    if body.channel_id:
        if not account.is_admin:
            raise PermissionDenied("Only an admin can set an agent's channel.")
        await check_channel(body.channel_id)
    if body.number_id:
        if not account.is_admin:
            raise PermissionDenied("Only an admin can set an agent's number.")
        await check_number(session, body.number_id)
    return await Agent.create(session, owner=account, **body.model_dump())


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
    # The run enters the queue when the request's transaction commits.
    await session.commit()
    try:
        return await DBOS.get_result_async(run_id)
    except HarnessError as error:
        raise ValidationError(f"Could not draft the agent: {error}") from error


@router.post("/improve-instructions", dependencies=[Depends(current_session_account)])
async def improve_agent_instructions(
    session: SessionDep, instructions: str = Body(..., embed=True)
) -> dict[str, str]:
    if not instructions.strip():
        raise ValidationError("The instructions are empty. Write instructions first.")
    run_id = await ImproveInstructions.start(subject=None, instructions=instructions)
    # The run enters the queue when the request's transaction commits.
    await session.commit()
    try:
        return {"instructions": await DBOS.get_result_async(run_id)}
    except HarnessError as error:
        raise ValidationError(f"Could not improve the instructions: {error}") from error


async def check_channel(channel_id: str) -> None:
    if channel_id not in [channel["id"] for channel in await SlackChannel.list_rooms()]:
        raise ValidationError(f"The bot is not in {channel_id}. Invite it to the channel first.")


async def check_number(session: AsyncSession, number_id: str) -> None:
    connection = await Waha.get_session(session, number_id)
    if (
        not connection
        or not connection.is_live
        or get_app(connection.identity["app"]).bot.access != BotAccess.PUBLIC
    ):
        raise ValidationError(
            f"{number_id} is not the number of a public Bot. Choose a public Bot's number."
        )


@router.get("/billing", response_model=schemas.AgentBillingResponse, response_model_by_alias=True)
async def get_agent_billing(
    session: SessionDep,
    harness: str,
    model: str,
    is_private: bool = Query(alias="isPrivate"),
    owner_id: str = Query(alias="ownerId"),
    account: Account = Depends(current_session_account),
) -> dict:
    if is_private and owner_id != account.id and not account.is_admin:
        raise PermissionDenied("Only an admin can read another owner's plan.")
    owner = await session.get(Account, owner_id)
    if not owner or owner.kind != AccountKind.OPERATOR:
        raise ValidationError("Choose an operator account as the owner.")
    agent = Agent(harness=harness, model=model, is_private=is_private, owner_id=owner_id)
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
    return await list_sign_ins(session, account.id)


@router.get(
    "/channels",
    response_model=list[schemas.AgentChannelResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def list_agent_channels(session: SessionDep) -> list[dict]:
    try:
        channels = await SlackChannel.list_rooms()
    except ServiceNotConnectedError:
        channels = []
    agents = {
        agent.channel_id: agent
        for agent in await session.scalars(
            select(Agent).where(
                Agent.is_active,
                Agent.channel_id.in_([channel["id"] for channel in channels]),
            )
        )
    }
    return [
        {
            "id": channel["id"],
            "name": channel["name"],
            "agent_id": agents[channel["id"]].id if channel["id"] in agents else None,
            "agent_name": agents[channel["id"]].name if channel["id"] in agents else None,
        }
        for channel in channels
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
    channel_name = None
    if agent.channel_id:
        try:
            channels = await SlackChannel.list_rooms()
        except Exception:
            logger.warning("Could not read the agent's Slack channel name", exc_info=True)
            channels = []
        channel_name = next(
            (channel["name"] for channel in channels if channel["id"] == agent.channel_id),
            agent.channel_id,
        )
    return {**usage, "channel_id": agent.channel_id, "channel_name": channel_name}


@router.get("/{agent_id}", response_model=schemas.AgentListResponse, response_model_by_alias=True)
async def get_agent(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> dict:
    agent = await Agent.get_for_account(session, agent_id, account)
    [details] = await list_agent_details(session, [agent], account, include_public_billing=True)
    return details


async def _agent_runs(
    session: AsyncSession, runs: Sequence[Run], asks: Sequence[Message]
) -> list[dict]:
    """The rows of the agent page, newest first: its runs and what people asked it."""
    conversations = {
        conversation.id: conversation
        for conversation in await session.scalars(
            select(Conversation).where(
                Conversation.id.in_([row.conversation_id for row in (*runs, *asks)])
            )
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
    inputs = await Run.list_inputs([run.id for run in runs if run.kind == RunTask.kind])
    tasks = {run_id: arguments["task"] for run_id, arguments in inputs.items()}
    rows = [
        {
            **RunResponse.model_validate(run).model_dump(),
            "type": "run",
            "task": tasks.get(run.id),
            "source": conversations[run.conversation_id].source,
            "room": rooms.get(run.conversation_id),
            "schedule_id": run.schedule_id,
            "schedule_cron": crons.get(run.schedule_id),
        }
        for run in runs
    ] + [
        {
            "type": "ask",
            "id": ask.id,
            "body": ask.body,
            "transcript": ask.transcript,
            "file": ask.file,
            "state": ask.state,
            "created_at": ask.created_at,
            "account_username": conversations[ask.conversation_id].account.username,
            "source": conversations[ask.conversation_id].source,
            "room": rooms.get(ask.conversation_id),
            "cost_usd": ask.cost_usd,
        }
        for ask in asks
    ]
    return sorted(rows, key=lambda row: (row["created_at"], row["id"]), reverse=True)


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
    return await _agent_runs(session, runs, asks=[])


@router.get(
    "/{agent_id}/runs", response_model=schemas.RunPageResponse, response_model_by_alias=True
)
async def list_agent_runs(
    agent_id: str,
    session: SessionDep,
    account: Account = Depends(current_session_account),
    limit: int = Query(5, ge=1, le=100),
    before: str | None = None,
) -> schemas.RunPageResponse:
    agent = await Agent.get_for_account(session, agent_id, account)
    cursor = None
    if before:
        started = await session.scalar(
            select(Run.created_at)
            .where(Run.id == before)
            .union_all(select(Message.created_at).where(Message.id == before))
        )
        cursor = (started, before)
    runs = await Run.list_for_agent(
        session,
        agent.id,
        account=account,
        workflows=await account.list_workflow_names(),
        limit=limit + 1,
        before=cursor,
    )
    asks = await Message.list_for_agent(session, agent.id, limit=limit + 1, before=cursor)
    rows = await _agent_runs(session, runs, asks)
    return schemas.RunPageResponse(
        runs=rows[:limit], next_cursor=rows[limit - 1]["id"] if len(rows) > limit else None
    )


@router.get(
    "/{agent_id}/schedules",
    response_model=list[AgentScheduleListResponse],
    response_model_by_alias=True,
)
async def list_agent_schedules(
    agent_id: str,
    request: Request,
    session: SessionDep,
    account: Account = Depends(current_session_account),
) -> list[dict]:
    agent = await Agent.get_for_account(session, agent_id, account)
    usable_apps = {app.name for app in await account.list_usable_apps()}
    usable_tools = {
        tool for tool, app in request.app.state.tool_apps.items() if not app or app in usable_apps
    }
    schedules = [
        schedule
        for schedule in await Schedule.list_for_agent(session, agent.id)
        if schedule.tool in usable_tools
    ]
    states = await Schedule.list_enabled(schedules)
    rooms = await Channel.list_room_names([schedule.conversation for schedule in schedules])
    return [
        {
            **AgentScheduleResponse.model_validate(schedule).model_dump(),
            "task": schedule.arguments.get("task") if schedule.tool == "chat_run_task" else None,
            "next_run_at": schedule.next_run_at if states[schedule.schedule_name] else None,
            "is_enabled": states[schedule.schedule_name],
            "room": rooms.get(schedule.conversation_id),
        }
        for schedule in schedules
    ]


@router.put(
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
) -> Agent:
    agent = await Agent.get_for_account(session, agent_id, account)
    channel_id = body.channel_id
    if account.is_admin and not body.is_private and channel_id and channel_id != agent.channel_id:
        await check_channel(channel_id)
    number_id = body.number_id
    if account.is_admin and not body.is_private and number_id and number_id != agent.number_id:
        await check_number(session, number_id)
    await agent.replace(session, editor=account, **body.model_dump())
    return agent


@router.delete("/{agent_id}", status_code=204, dependencies=[Depends(require_agent_editor)])
async def delete_agent(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    agent = await Agent.get_for_account(session, agent_id, account)
    await agent.delete()


@media_router.get("/{file_id}")
async def get_picture(session: SessionDep, file_id: str, request: Request) -> Response:
    """A channel's servers fetch an agent's picture at a public address, with no sign-in.
    Only a file that is an agent's picture answers here."""
    if not await session.scalar(
        select(Agent.id).where(Agent.is_active, Agent.picture == File(id=file_id))
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Picture not found.")
    return await get_file(session, file_id, request)
