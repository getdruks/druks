"""Run the body of a workflow in the apps box, up to its next operation."""

import asyncio
import logging

from druks.accounts.context import current_account_id
from druks.durable.exceptions import FatalError
from druks.harnesses.exceptions import HarnessError
from druks.workflows import Workflow, _bind_instance, current_workflow

from .exceptions import OperationFailedError
from .replay import Replay, current_replay, to_json_value
from .schemas import StepCall

logger = logging.getLogger(__name__)


async def take_step(workflow: type[Workflow], run_id: str, call: StepCall) -> dict:
    """The next operation of the run. A cancel stops the step that runs, and waits for its
    end."""
    replay = Replay(run_id, call)
    body = asyncio.create_task(_run_body(workflow, replay))
    try:
        return await replay.answer
    finally:
        tasks = {body, replay.operation_task or body}
        for task in tasks:
            task.cancel()
        # The next call of the run must find no step of this one.
        if replay.answer.cancelled():
            await asyncio.wait(tasks)


async def _run_body(workflow: type[Workflow], replay: Replay) -> None:
    call = replay.call
    current_replay.set(replay)
    current_account_id.set(call.account_id)
    try:
        instance, run_kwargs = _bind_instance(
            workflow, subject=call.subject, input_=call.input, account=None
        )
        instance.account_id = call.account_id
        instance._workflow_id = replay.run_id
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
