from datetime import datetime

from dbos import DBOS

from druks import registry

from . import constants
from .steps import start_from_trigger


@DBOS.workflow(name=constants.TIMER_WORKFLOW)
async def run_timer(kind: str, row_id: int, time: str, account_id: str | None) -> None:
    """The timer that ``actions.set_timers`` sets. Run the step ``schedule.time`` of the
    workflow ``kind``, and start the run that the step lists, as ``start_from_trigger``
    says. DBOS records the start as a child of the timer, so a replay starts no run
    again. A workflow that the files no longer hold, or that no longer runs on a ``time``
    field, starts nothing, and the timer finishes."""
    workflow = registry.get_workflow(kind)
    if workflow and hasattr(workflow, "schedule.time"):
        # A timer has no run, so the step runs on a bare instance, which holds nothing.
        listed = await getattr(workflow(), "schedule.time")(
            row_id, datetime.fromisoformat(time), account_id
        )
        await start_from_trigger(listed, f"The timer of {kind}")
