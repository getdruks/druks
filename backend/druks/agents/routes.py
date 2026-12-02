import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from dbos import DBOS
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from pydantic import ValidationError as OutputValidationError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.dependencies import current_session_account
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents import schemas
from druks.agents.constants import DRAFT_PROMPT, IMPROVE_INSTRUCTIONS_PROMPT, PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.api.dependencies import SessionDep
from druks.chat import service as chat_service
from druks.chat.channels.base import Channel
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.enums import ConversationKind
from druks.chat.exceptions import ChatError
from druks.chat.models import Conversation
from druks.chat.schemas import ConversationDetailResponse
from druks.durable.models import Run
from druks.durable.reads import list_run_responses
from druks.durable.schemas import RunPageResponse, RunResponse
from druks.exceptions import PermissionDenied, ValidationError
from druks.files import File
from druks.files.routes import get_file
from druks.harnesses.exceptions import HarnessError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.registry import get_harnesses
from druks.locks import lock
from druks.sandbox.client import sandbox_client
from druks.sandbox.models import SandboxIdentity
from druks.schedules.models import Schedule
from druks.schedules.schemas import AgentScheduleResponse
from druks.services.exceptions import ServiceNotConnectedError
from druks.skills.models import Skill

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/agents", tags=["agents"])
media_router = APIRouter(prefix="/media", tags=["media"])


@router.get("/previews/{draft_key}", response_model=ConversationDetailResponse | None)
async def get_agent_preview(
    draft_key: str,
    session: SessionDep,
    agent_id: str | None = Query(None, alias="agentId"),
    owner_id: str | None = Query(None, alias="ownerId"),
    is_private: bool = Query(False, alias="isPrivate"),
    account: Account = Depends(current_session_account),
) -> ConversationDetailResponse | None:
    if agent_id:
        agent = await Agent.get_for_account(session, agent_id, account)
        if not account.can_edit(agent):
            raise PermissionDenied("Only the agent's owner or an admin can preview it.")
        if not account.can_talk_to(agent):
            raise PermissionDenied(PRIVATE_AGENT_MESSAGE)
    if not account.can_talk_to(Agent(owner_id=owner_id or account.id, is_private=is_private)):
        raise PermissionDenied(PRIVATE_AGENT_MESSAGE)
    conversation = await Conversation.get_preview(session, account, draft_key)
    if conversation:
        await session.refresh(conversation, ["messages", "cost_usd"])
        return ConversationDetailResponse.from_conversation(conversation)


@router.delete("/previews/{draft_key}", status_code=204)
async def delete_agent_preview(
    draft_key: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    conversation = await Conversation.get_preview(session, account, draft_key)
    if conversation:
        if conversation.agent_id:
            raise ValidationError("Use Start over to clear a saved agent's preview.")
        await conversation.delete()
        await session.commit()
        async with lock(f"chat:account:{account.id}"):
            identity = await SandboxIdentity.lookup(
                session, account_id=account.id, run_id=None, scoped_to=conversation.sandbox_scope
            )
            if identity:
                await sandbox_client.release(host_id=identity.host_id)


@router.put("/previews/{draft_key}", response_model=ConversationDetailResponse)
async def preview_agent(
    draft_key: str,
    session: SessionDep,
    draft: schemas.AgentPreviewRequest,
    agent_id: str | None = Body(None, alias="agentId"),
    body: str = Body(""),
    start_over: bool = Body(False, alias="startOver"),
    account: Account = Depends(current_session_account),
) -> ConversationDetailResponse:
    if not draft_key or len(draft_key) > 200:
        raise ValidationError("The draft key is invalid. Reload the editor.")
    owner_id = account.id
    if agent_id:
        agent = await Agent.get_for_account(session, agent_id, account)
        if not account.can_edit(agent):
            raise PermissionDenied("Only the agent's owner or an admin can preview it.")
        if not account.can_talk_to(agent):
            raise PermissionDenied(PRIVATE_AGENT_MESSAGE)
        if draft_key != agent_id:
            raise ValidationError("Use the agent id as the draft key for Edit.")
        owner_id = agent.owner_id
    if draft.owner_id != owner_id and not account.is_admin:
        raise PermissionDenied("Only an admin can change an agent's owner.")
    owner = await session.get(Account, draft.owner_id)
    if not owner or owner.kind != AccountKind.OPERATOR:
        raise ValidationError("Choose an operator account as the owner.")
    candidate = Agent(**draft.model_dump())
    if not account.can_talk_to(candidate):
        raise PermissionDenied(PRIVATE_AGENT_MESSAGE)
    if start_over and body.strip():
        raise ValidationError(
            "Start over makes an empty preview. Send your message after it starts."
        )
    if not start_over:
        await Agent._check_harness(
            session, candidate.harness, candidate.model, candidate.is_private
        )
        candidate.skills = await Agent._get_skills(session, candidate.skills)
    values = {**draft.model_dump(), "skills": candidate.skills}
    if agent_id:
        # Match deletion's lock order. Release all locks before starting delivery.
        agent = await session.scalar(
            select(Agent)
            .where(Agent.id == agent_id, Agent.deleted_at.is_(None))
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if not agent or not account.can_edit(agent) or not account.can_talk_to(agent):
            raise PermissionDenied("The agent is no longer available for this preview.")
    await session.execute(
        insert(Conversation)
        .values(
            account_id=account.id,
            agent_id=agent_id,
            kind=ConversationKind.PREVIEW,
            draft_key=draft_key,
            draft=values,
        )
        .on_conflict_do_nothing(
            index_elements=["account_id", "draft_key"],
            index_where=text("draft_key IS NOT NULL AND deleted_at IS NULL"),
        )
    )
    conversation = await session.scalar(
        select(Conversation)
        .where(
            Conversation.account_id == account.id,
            Conversation.draft_key == draft_key,
            Conversation.deleted_at.is_(None),
        )
        .with_for_update(of=Conversation)
        .execution_options(populate_existing=True)
    )
    if conversation.agent_id != agent_id:
        raise ValidationError("This preview belongs to another draft. Reload the editor.")
    if start_over:
        await conversation.delete()
        conversation = Conversation(
            account_id=account.id,
            agent_id=agent_id,
            kind=ConversationKind.PREVIEW,
            draft_key=draft_key,
            draft=values,
        )
        session.add(conversation)
        await session.flush()
    elif await conversation.get_unanswered_message(session):
        raise HTTPException(409, "The agent is answering. Stop it or wait before sending again.")
    conversation.draft = values
    await session.flush()
    if body.strip():
        await conversation.create_message(session, body)
    await session.commit()
    if body.strip():
        await DBOS.start_workflow_async(chat_service.deliver, conversation.id)
    await session.refresh(
        conversation,
        ["messages", "message_count", "active_message_id", "last_message_at", "cost_usd"],
    )
    return ConversationDetailResponse.from_conversation(conversation)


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
    now = datetime.now(ZoneInfo(account.timezone))
    since = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    kinds = await account.list_usable_kinds()
    activity = await Agent.list_activity(
        session, [agent.id for agent in agents], kinds=kinds, since=since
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
    return await Agent.create(session, owner=account, **body.model_dump())


@router.post("/draft", response_model=schemas.AgentDraft, response_model_by_alias=True)
async def draft_agent(
    session: SessionDep,
    description: schemas.NonBlank = Body(..., embed=True),
    harness: str = Body(...),
    model: str = Body(...),
    is_private: bool = Body(..., alias="isPrivate"),
    account: Account = Depends(current_session_account),
) -> schemas.AgentDraft:
    default_choice = {"harness": harness, "model": model, "isPrivate": is_private}
    choices = []
    for catalog in await ProviderCatalog.list_all(session):
        if not catalog.models:
            continue
        for installed_harness in get_harnesses():
            for private_access in (True, False):
                candidate = Agent(
                    harness=installed_harness.name,
                    model=catalog.models[0]["id"],
                    is_private=private_access,
                    owner_id=account.id,
                )
                try:
                    await Agent._check_harness(
                        session, candidate.harness, candidate.model, private_access
                    )
                    await candidate.get_config(session)
                except (HarnessError, ValidationError):
                    continue
                choices.extend(
                    {
                        "harness": installed_harness.name,
                        "model": catalog_model["id"],
                        "isPrivate": private_access,
                    }
                    for catalog_model in catalog.models
                )
    if not choices:
        raise ValidationError(
            "No model can run this agent. Connect a subscription or add a shared API key "
            "in Settings → Providers."
        )
    skills = [
        {"name": skill.name, "description": skill.description}
        for skill in await Skill.list_enabled(session)
    ]
    prompt = DRAFT_PROMPT.format(
        skills=json.dumps(skills), choices=json.dumps(choices), description=json.dumps(description)
    )
    try:
        reply = await chat_service.get_reply(session, account.id, prompt)
    except ChatError as error:
        raise ValidationError(f"Could not draft the agent: {error}") from error
    decoder = json.JSONDecoder()
    draft_fields = {field.alias or name for name, field in schemas.AgentDraft.model_fields.items()}
    for start in (index for index, character in enumerate(reply) if character == "{"):
        try:
            values, _ = decoder.raw_decode(reply, start)
        except json.JSONDecodeError:
            continue
        if draft_fields <= values.keys():
            break
    else:
        raise ValidationError("The model returned an invalid draft. Try again.")
    try:
        draft = schemas.AgentDraft.model_validate(values)
    except OutputValidationError as error:
        raise ValidationError("The model returned an invalid draft. Try again.") from error
    choice = {"harness": draft.harness, "model": draft.model, "isPrivate": draft.is_private}
    if choice not in choices:
        fallback = default_choice if default_choice in choices else choices[0]
        draft.harness = fallback["harness"]
        draft.model = fallback["model"]
        draft.is_private = fallback["isPrivate"]
    await Agent._check_harness(session, draft.harness, draft.model, draft.is_private)
    enabled = {skill["name"] for skill in skills}
    draft.skills = await Agent._get_skills(
        session, [name for name in draft.skills if name in enabled]
    )
    return draft


@router.post("/improve-instructions")
async def improve_agent_instructions(
    session: SessionDep,
    instructions: str = Body(..., embed=True),
    account: Account = Depends(current_session_account),
) -> dict[str, str]:
    if not instructions.strip():
        raise ValidationError("The instructions are empty. Write instructions first.")
    prompt = IMPROVE_INSTRUCTIONS_PROMPT.format(instructions=json.dumps(instructions))
    try:
        improved = await chat_service.get_reply(session, account.id, prompt)
    except ChatError as error:
        raise ValidationError(f"Could not improve the instructions: {error}") from error
    return {"instructions": improved}


async def check_channel(channel_id: str) -> None:
    if channel_id not in [channel["id"] for channel in await SlackChannel.list_rooms()]:
        raise HTTPException(
            status_code=422,
            detail=f"The bot is not in {channel_id}. Invite it to the channel first.",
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
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get(
    "/channels", response_model=list[schemas.AgentChannelResponse], response_model_by_alias=True
)
async def list_agent_channels(
    session: SessionDep, account: Account = Depends(current_session_account)
) -> list[dict]:
    try:
        channels = await SlackChannel.list_rooms()
    except ServiceNotConnectedError:
        channels = []
    agents = {
        agent.channel_id: agent
        for agent in await session.scalars(
            select(Agent).where(
                Agent.deleted_at.is_(None),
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


@router.get("/{agent_id}/waiting", response_model=list[RunResponse], response_model_by_alias=True)
async def list_agent_waiting_runs(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> list[RunResponse]:
    agent = await Agent.get_for_account(session, agent_id, account)
    runs = await Run.list_for_agent(
        session, agent.id, kinds=await account.list_usable_kinds(), waiting_for=account
    )
    return await list_run_responses(session, runs, account)


@router.get("/{agent_id}/runs", response_model=RunPageResponse, response_model_by_alias=True)
async def list_agent_runs(
    agent_id: str,
    session: SessionDep,
    account: Account = Depends(current_session_account),
    limit: int = Query(5, ge=1, le=100),
    before: str | None = None,
) -> RunPageResponse:
    agent = await Agent.get_for_account(session, agent_id, account)
    runs = await Run.list_for_agent(
        session, agent.id, kinds=await account.list_usable_kinds(), limit=limit + 1, before=before
    )
    return RunPageResponse(
        runs=await list_run_responses(session, runs[:limit], account),
        next_cursor=runs[limit - 1].id if len(runs) > limit else None,
    )


@router.get(
    "/{agent_id}/schedules",
    response_model=list[AgentScheduleResponse],
    response_model_by_alias=True,
)
async def list_agent_schedules(
    agent_id: str,
    request: Request,
    session: SessionDep,
    account: Account = Depends(current_session_account),
) -> list[AgentScheduleResponse]:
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
        AgentScheduleResponse.from_schedule(
            schedule,
            is_enabled=states[schedule.schedule_name],
            room=rooms.get(schedule.conversation_id),
            instruction=(
                schedule.arguments.get("instruction")
                if schedule.tool == "chat_run_instruction"
                else None
            ),
        )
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
        select(Agent.id).where(Agent.deleted_at.is_(None), Agent.picture == File(id=file_id))
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "picture not found")
    return await get_file(session, file_id, request)
