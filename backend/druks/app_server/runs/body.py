"""Run the body of a workflow in the app server, up to its next operation."""

import asyncio

from druks.accounts.models import Account
from druks.app_server.schemas import StepRequest
from druks.durable.engine import step_session
from druks.workflows import Workflow

from .replay import Replay


async def answer_step(workflow: type[Workflow], run_id: str, request: StepRequest) -> dict:
    """The next operation of the run, with the actions of the run that core did not do yet. A
    cancel stops the step that runs, and waits for its end."""
    # The body must not catch a failure of this read. The call fails, and core calls again.
    async with step_session() as session:
        account = await session.get_one(Account, request.account_id)
    replay = Replay(run_id, request)
    body_task = asyncio.create_task(replay.run_body(workflow, account))
    try:
        answer = await replay.answer
    finally:
        tasks = {body_task, replay.operation_task or body_task}
        for task in tasks:
            task.cancel()
        # The next call of the run must find no step of this one.
        if replay.answer.cancelled():
            await asyncio.wait(tasks)
    # A body that core still asks about has not ended its operation.
    if not request.question and (actions := await replay.list_actions()):
        answer["actions"] = actions
    return answer
