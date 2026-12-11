import asyncio
import contextvars
from datetime import datetime

import httpx2
from dbos import DBOS, StepOptions
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from fastmcp.client.transports import StreamableHttpTransport

from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.chat import service as chat_service
from druks.chat.constants import CONVERSATION_HEADER, REFUSED_MESSAGE, SKIPPED_MESSAGE
from druks.chat.enums import MessageRole
from druks.durable.engine import step_session
from druks.mcp.constants import BEARER_PREFIX
from druks.mcp.inbound import get_druks_account_token

from .constants import RUN_SCHEDULE_WORKFLOW, SCHEDULE_HEADER, SCHEDULE_KEY_NAME
from .exceptions import ScheduleSkipped
from .models import Schedule


async def apply_schedule(schedule: Schedule) -> None:
    """Make or replace the DBOS schedule that fires the schedule's due times, in the
    timezone of its account. A time that passes while Druks is down does not fire later."""
    await DBOS.apply_schedules_async(
        [
            {
                "schedule_name": schedule.schedule_name,
                "workflow_fn": run_schedule,
                "schedule": schedule.cron,
                "context": {"schedule_id": schedule.id},
                "cron_timezone": schedule.account.local_timezone,
            }
        ]
    )


@DBOS.workflow(name=RUN_SCHEDULE_WORKFLOW)
async def run_schedule(scheduled_at: datetime, context: dict) -> None:
    """Make the schedule's tool call at a due time. When Druks skips the call, the
    conversation hears why, and the due time fails."""
    try:
        await DBOS.run_step_async(
            StepOptions(name=f"{RUN_SCHEDULE_WORKFLOW}.call"), call_tool, context["schedule_id"]
        )
    except ScheduleSkipped as skipped:
        conversation_id = await DBOS.run_step_async(
            StepOptions(name=f"{RUN_SCHEDULE_WORKFLOW}.report_skip"),
            report_skip,
            context["schedule_id"],
            str(skipped),
        )
        if conversation_id:
            await DBOS.start_workflow_async(chat_service.deliver, conversation_id)
        raise


async def call_tool(schedule_id: str) -> None:
    """Call the schedule's tool through Druks' own MCP server, as its conversation's agent
    calls it. The call stays in this process, so it needs no address of /mcp. Raises
    ``ScheduleSkipped`` when the call cannot be made or the tool refuses."""
    async with step_session() as session:
        schedule = await Schedule.get_or_none(session, schedule_id)
        if not schedule:
            return
        conversation = schedule.conversation
        # The agent can change owner or turn private after the schedule was made.
        if conversation.agent and not conversation.account.can_talk_to(conversation.agent):
            raise ScheduleSkipped(PRIVATE_AGENT_MESSAGE)
        key = await get_druks_account_token(
            session,
            schedule.account_id,
            chat_service.get_agent_tools(conversation),
            name=SCHEDULE_KEY_NAME,
        )
        bearer = key.secrets["value"].removeprefix(BEARER_PREFIX)
        tool, arguments, conversation_id = (
            schedule.tool,
            schedule.arguments,
            schedule.conversation_id,
        )
    # The API loads this module, so its app comes in at the call.
    from druks.api.server import app  # noqa: PLC0415

    def get_client(**kwargs) -> httpx2.AsyncClient:
        # An error in the endpoint comes back as its own answer.
        transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
        return httpx2.AsyncClient(transport=transport, **kwargs)

    async def call() -> CallToolResult:
        transport = StreamableHttpTransport(
            "http://druks/mcp",
            headers={CONVERSATION_HEADER: conversation_id, SCHEDULE_HEADER: schedule_id},
            auth=bearer,
            httpx_client_factory=get_client,
        )
        async with Client(transport) as client:
            return await client.call_tool(tool, arguments, raise_on_error=False)

    # The tool runs in a context of its own, as a request from outside does, and not
    # inside this step.
    result = await asyncio.create_task(call(), context=contextvars.Context())
    if result.is_error:
        raise ScheduleSkipped(
            " ".join(block.text for block in result.content if block.type == "text")
        )


async def report_skip(schedule_id: str, reason: str) -> str | None:
    """Tell the schedule's conversation why Druks skipped the call. Returns the
    conversation to deliver. A schedule that a person stopped since gets no report. When
    the agent no longer answers the owner, Druks says why itself and no turn runs."""
    async with step_session() as session:
        schedule = await Schedule.get_or_none(session, schedule_id)
        if not schedule:
            return
        conversation = schedule.conversation
        if conversation.agent and not conversation.account.can_talk_to(conversation.agent):
            notice = await conversation.create_message(
                session,
                REFUSED_MESSAGE.format(tool=schedule.tool, reason=reason),
                role=MessageRole.ASSISTANT,
            )
            await session.commit()
            await chat_service.send_assistant_message(session, conversation, notice)
            return
        return await chat_service.report_outcome(
            session,
            schedule.conversation_id,
            SKIPPED_MESSAGE.format(tool=schedule.tool, reason=reason),
        )
