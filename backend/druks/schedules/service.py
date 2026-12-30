import json
from datetime import datetime

from dbos import DBOS, StepOptions, WorkflowSerializationFormat, WorkflowStatusString
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.chat import service as chat_service
from druks.chat.channels.base import Channel
from druks.chat.constants import REFUSED_MESSAGE, SKIPPED_MESSAGE
from druks.chat.enums import ConversationKind, MessageRole
from druks.chat.models import Conversation
from druks.chat.workflows import RunTask
from druks.durable.dbos_state import latest_invocations
from druks.durable.engine import step_session
from druks.durable.enums import RunState
from druks.durable.models import Run
from druks.manifests.spec import make_label
from druks.manifests.workflow_pages import first_line, list_text_outputs
from druks.mcp.exceptions import ToolCallRefused
from druks.mcp.server import get_argument_text, list_argument_rows, run_tool
from druks.models import snake_name
from druks.registry import channel_registry, workflow_registry

from . import constants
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


@DBOS.workflow(name=constants.RUN_SCHEDULE_WORKFLOW)
async def run_schedule(scheduled_at: datetime, context: dict) -> None:
    """Make the schedule's tool calls at a due time, one for each item. When Druks skips a
    call, the conversation hears why, and the due time fails after the last item."""
    schedule_id = context["schedule_id"]
    items = await DBOS.run_step_async(
        StepOptions(name=f"{constants.RUN_SCHEDULE_WORKFLOW}.items"), list_items, schedule_id
    )
    skipped = []
    for item in items:
        try:
            await DBOS.run_step_async(
                StepOptions(name=f"{constants.RUN_SCHEDULE_WORKFLOW}.call"),
                call_tool,
                schedule_id,
                item,
            )
        except ScheduleSkipped as error:
            reason = str(error)
            skipped.append({"item": item, "reason": reason})
            if item:
                reason = f"{json.dumps(item, ensure_ascii=False)}: {reason}"
            conversation_id = await DBOS.run_step_async(
                StepOptions(name=f"{constants.RUN_SCHEDULE_WORKFLOW}.report_skip"),
                report_skip,
                schedule_id,
                reason,
            )
            if conversation_id:
                await DBOS.start_workflow_async(chat_service.deliver, conversation_id)
    if skipped:
        await DBOS.set_event_async(
            constants.SKIPPED_CALLS_EVENT,
            skipped,
            serialization_type=WorkflowSerializationFormat.PORTABLE,
        )
        raise ScheduleSkipped("\n".join(call["reason"] for call in skipped))


async def list_items(schedule_id: str) -> list[dict | None]:
    """The item of each call to make now. A stopped schedule makes no calls."""
    async with step_session() as session:
        schedule = await Schedule.get_or_none(session, schedule_id)
        return schedule.items if schedule else []


async def call_tool(schedule_id: str, item: dict | None = None) -> None:
    """Call the schedule's tool for ``item``, as its conversation's agent calls it. Raises
    ``ScheduleSkipped`` when the agent no longer answers the owner, or the tool refuses."""
    async with step_session() as session:
        schedule = await Schedule.get_or_none(session, schedule_id)
        if not schedule:
            return
        conversation = schedule.conversation
        # The agent can change owner or turn private after the schedule was made.
        if conversation.agent and not conversation.agent.is_visible_to(conversation.account):
            owner = await session.get(Account, conversation.agent.owner_id)
            raise ScheduleSkipped(PRIVATE_AGENT_MESSAGE.format(owner=owner.username))
        try:
            await run_tool(
                session,
                conversation,
                schedule.tool,
                schedule.get_arguments(item),
                allowed_tools=chat_service.get_agent_tools(conversation),
                key_name=constants.SCHEDULE_KEY_NAME,
                schedule_id=schedule_id,
                schedule_item=item,
            )
        except ToolCallRefused as error:
            raise ScheduleSkipped(str(error)) from error


async def report_skip(schedule_id: str, reason: str) -> str | None:
    """Tell the schedule's conversation why Druks skipped the call. Returns the
    conversation to deliver. A schedule that a person stopped since gets no report. When
    the agent no longer answers the owner, Druks says why itself and no turn runs."""
    async with step_session() as session:
        schedule = await Schedule.get_or_none(session, schedule_id)
        if not schedule:
            return
        conversation = schedule.conversation
        if conversation.agent and not conversation.agent.is_visible_to(conversation.account):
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


def get_room_channel() -> type[Channel]:
    """The channel where a schedule can report at the top of a room."""
    (channel,) = [channel for channel in channel_registry.all() if channel.has_room_messaging]
    return channel


async def list_usable_tools(account: Account, tool_apps: dict[str, str]) -> set[str]:
    """The tools of Druks, and of the apps that ``account`` can use. ``tool_apps`` names the
    app of each loaded tool."""
    apps = {app.name for app in await account.list_usable_apps()}
    return {tool for tool, app in tool_apps.items() if not app or app in apps}


def can_read_calls(schedule: Schedule, account: Account) -> bool:
    """Whether ``account`` sees what the schedule is for, and so the result of each item."""
    return schedule.account_id == account.id or schedule.tool == constants.TASK_TOOL


def list_fields(parameters: dict) -> list[dict]:
    """The arguments that a form can edit, from the input schema of a tool."""
    fields = []
    for name, argument in parameters["properties"].items():
        types = [
            choice["type"]
            for choice in argument.get("anyOf", [argument])
            if choice.get("type") in ("string", "integer", "number", "boolean")
        ]
        if types:
            fields.append(
                {
                    "name": name,
                    "title": make_label(snake_name(name)),
                    "type": types[0],
                    "required": name in parameters["required"],
                }
            )
    return fields


def get_details(schedule: Schedule, account: Account, parameters: dict[str, dict]) -> dict:
    """What ``account`` reads of the calls: all of them for the owner, and the task and its
    items for everyone else. ``parameters`` holds the input schema of each loaded tool."""
    details = {"task": None, "arguments": None, "for_each": [], "fields": []}
    if schedule.tool == constants.TASK_TOOL:
        details["task"] = schedule.arguments.get("task")
        details["for_each"] = [
            {name: value for name, value in item.items() if name in ("item", "task")}
            for item in schedule.for_each
        ]
    if schedule.account_id == account.id:
        details["arguments"] = schedule.arguments
        details["for_each"] = schedule.for_each
        # A schedule outlives its tool when its app is removed.
        if schedule.tool in parameters:
            details["fields"] = list_fields(parameters[schedule.tool])
    return details


def get_start_question(schedule: Schedule, destination: Conversation, *, title: str) -> str:
    """What the person reads before the schedule starts. ``destination`` is where its runs
    report."""
    rows = list_argument_rows(schedule.arguments)
    # The task says what its tool does.
    if schedule.tool != constants.TASK_TOOL:
        rows.insert(0, f"- Tool: {get_argument_text(schedule.tool)}")
    if destination.kind == ConversationKind.SCHEDULE:
        rows.append(f"- Reports in: {get_argument_text(destination.title)}")
    rows += [
        f"- Next time: {schedule.next_run_at:%A %d %B, %H:%M} ({schedule.account.local_timezone})",
        f"- Cron: `{schedule.cron}`",
    ]
    for item in schedule.for_each:
        rows.append(f"- For: {', '.join(get_argument_text(value) for value in item.values())}")
    return "\n\n".join([title, "\n".join(rows)])


def list_answer_names(kind: str) -> list[str]:
    """The outputs of a workflow that can hold its answer in text, the first choice first."""
    if kind == RunTask.kind:
        # A run from before the summary has only its answer.
        return ["summary", "answer"]
    if kind in workflow_registry:
        workflow = workflow_registry.get(kind)
        if workflow.manifest:
            return list_text_outputs(workflow.manifest)
        if workflow._app_server_file:
            return workflow._app_server_file["text_outputs"]
    return []


async def add_result_texts(results: list[dict]) -> list[dict]:
    """Each result with its run, if its call started one, and with the first line of the
    answer or of the reason that there is none."""
    finished = [
        result["id"]
        for result in results
        if result["state"] == RunState.FINISHED and list_answer_names(result["kind"])
    ]
    outputs = await Run.list_outputs(finished) if finished else {}
    with_texts = []
    for result in results:
        text = None
        if result["state"] in (RunState.FAILED, RunState.ORPHANED, constants.SKIPPED_STATE):
            text = result["reason"]
        elif result["id"] in outputs:
            output = outputs[result["id"]]
            answers = [output.get(name) for name in list_answer_names(result["kind"])]
            text = next(filter(None, answers), None)
        with_texts.append(
            {
                **result,
                "run_id": result["id"] if result["kind"] else None,
                "text": first_line(text) if text else None,
            }
        )
    return with_texts


async def list_latest_item_results(
    session: AsyncSession, account: Account, schedules: list[Schedule]
) -> dict[str, list[dict | None]]:
    """The newest result, with its text, of each item of ``schedules`` that ``account``
    sees, by the id of the schedule and in the order of its items. An item with no result
    has None."""
    latest: dict[str, dict[str, dict]] = {schedule.id: {} for schedule in schedules}
    for result in await add_result_texts(
        await Schedule.list_latest_results(session, account, schedules)
    ):
        item = json.dumps(result["schedule_item"], sort_keys=True)
        latest[result["schedule_id"]][item] = result
    # As with a skip, only the owner sees the outcome of a due time.
    own_names = [
        schedule.schedule_name for schedule in schedules if schedule.account_id == account.id
    ]
    due_times = {
        due_time.schedule_name: due_time
        for due_time in await session.execute(latest_invocations(own_names, limit=1))
    }
    return {
        schedule.id: [
            get_result_without_run(due_times.get(schedule.schedule_name), latest[schedule.id])
            or latest[schedule.id].get(json.dumps(item, sort_keys=True))
            for item in schedule.items
        ]
        for schedule in schedules
    }


def get_result_without_run(due_time: Row | None, results: dict[str, dict]) -> dict | None:
    """The newest due time as a result, when it left none of ``results``: its tool starts no
    run, or an error stopped it before a call. None when it left one, or there is none."""
    if not due_time:
        return None
    # A run keeps whole seconds, so it can look older than the due time that started it.
    started_at = due_time.created_at.replace(microsecond=0)
    if due_time.status == WorkflowStatusString.SUCCESS.value and not results:
        state = RunState.FINISHED
    elif due_time.status == WorkflowStatusString.ERROR.value and all(
        result["created_at"] < started_at for result in results.values()
    ):
        state = RunState.FAILED
    else:
        return None
    return {"run_id": None, "created_at": due_time.created_at, "state": state, "text": None}
