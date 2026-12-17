import json
from datetime import datetime

from dbos import DBOS, StepOptions, WorkflowSerializationFormat

from druks.chat import service as chat_service

from . import constants, service
from .exceptions import ScheduleSkipped


@DBOS.workflow(name=constants.RUN_SCHEDULE_WORKFLOW)
async def run_schedule(scheduled_at: datetime, context: dict) -> None:
    """Make the schedule's tool calls at a due time, one for each item. When Druks skips a
    call, the conversation hears why, and the due time fails after the last item."""
    schedule_id = context["schedule_id"]
    items = await DBOS.run_step_async(
        StepOptions(name=f"{constants.RUN_SCHEDULE_WORKFLOW}.items"),
        service.list_items,
        schedule_id,
    )
    skipped = []
    for item in items:
        try:
            await DBOS.run_step_async(
                StepOptions(name=f"{constants.RUN_SCHEDULE_WORKFLOW}.call"),
                service.call_tool,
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
                service.report_skip,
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
