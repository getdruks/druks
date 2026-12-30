"""Run the body of a workflow in the app server, up to its next operation."""

import asyncio
import logging

from pydantic import ValidationError

from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.durable.engine import step_session
from druks.durable.exceptions import FatalError
from druks.harnesses.exceptions import HarnessError
from druks.workflows import Workflow, _bind_instance, current_workflow

from .calls import to_json_value
from .exceptions import OperationFailedError
from .models import Action
from .replay import Replay, current_replay
from .schemas import StepCall

logger = logging.getLogger(__name__)


async def take_step(workflow: type[Workflow], run_id: str, call: StepCall) -> dict:
    """The next operation of the run, with the actions of the run that core did not do yet. A
    cancel stops the step that runs, and waits for its end."""
    # The body must not catch a failure of this read. The call fails, and core calls again.
    async with step_session() as session:
        account = await session.get_one(Account, call.account_id)
    replay = Replay(run_id, call)
    body = asyncio.create_task(_run_body(workflow, replay, account))
    try:
        answer = await replay.answer
    finally:
        tasks = {body, replay.operation_task or body}
        for task in tasks:
            task.cancel()
        # The next call of the run must find no step of this one.
        if replay.answer.cancelled():
            await asyncio.wait(tasks)
    # A body that core still asks about has not ended its operation.
    if not call.question:
        async with step_session() as session:
            if actions := await Action.list_for_call(session, run_id):
                answer["actions"] = [action.dump() for action in actions]
    return answer


async def _run_body(workflow: type[Workflow], replay: Replay, account: Account) -> None:
    call = replay.call
    current_replay.set(replay)
    current_account_id.set(account.id)
    try:
        try:
            instance, run_kwargs = _bind_instance(
                workflow, subject=call.subject, input_=call.input, account=account
            )
        except ValidationError as error:
            if not call.history:
                raise
            # The code of the app changed since the start of the run.
            replay.fail(
                f"The new code of the workflow does not take the input of this run: {error} "
                "A retry keeps this input, so start the workflow again."
            )
        instance._workflow_id = replay.id
        current_workflow.set(instance)
        replay.finish(await getattr(instance, workflow._body_method)(**run_kwargs))
    except FatalError as error:
        reason, topic, facts = str(error), error.broadcast_topic, {}
        try:
            facts = to_json_value(error.broadcast_facts)
        except Exception as unsaved:
            logger.exception("The facts of the signal %s are not JSON.", topic)
            reason = f"{reason} No subscriber hears {topic}: its facts are not JSON. {unsaved}"
            topic = ""
        replay.fail(reason, code=error.code, broadcast_topic=topic, broadcast_facts=facts)
    except (OperationFailedError, HarnessError) as error:
        replay.fail(str(error), code=error.code)
    except Exception as error:
        logger.exception("The run failed.")
        replay.fail(str(error))
    except asyncio.CancelledError:
        # With an answer, this changes nothing. Without one, the body cancelled itself.
        replay.fail("The workflow cancelled itself.")
