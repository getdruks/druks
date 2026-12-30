"""What core does for the app server after a step or a route: the actions that it saved."""

import logging
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from functools import partial

from dbos import DBOS, EnqueueOptions, SetWorkflowID, StepOptions
from dbos import error as dbos_error
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from druks.accounts import context
from druks.accounts.models import Account
from druks.chat.models import Conversation
from druks.database import get_session
from druks.durable.constants import TASK_QUEUE
from druks.durable.engine import enqueue_in_transaction, step_session
from druks.durable.exceptions import FatalError, WorkflowError
from druks.events.models import Event
from druks.exceptions import PermissionDenied
from druks.manifests import steps as file_steps
from druks.manifests.actions import enqueue_timer
from druks.notifications.outbox import notify_account
from druks.signals import is_following_event, publish
from druks.workflows import _IO_RETRIES, Cause, current_cause

from .constants import ACTION_FAILED_REASON, ACTION_WORKFLOW, GIVE_UP_AFTER
from .errors import dump_error
from .models import Action, Receipt
from .steps import check_start_input, find_workflow

logger = logging.getLogger(__name__)

# How many events in a row, with no run between them, led to the one that core handles now.
# Without it, two subscribers that announce to each other never stop.
event_number: ContextVar[int] = ContextVar("event_number", default=0)

# The run or the request that got an action does it at once. After this time, it is gone.
_WAIT_FOR_CALLER = timedelta(minutes=1)
# Another try of these gives the same answer.
_REFUSALS = (FatalError, PermissionDenied, WorkflowError)
_RETRIES: StepOptions = {
    **_IO_RETRIES,
    # ast-grep-ignore: rule-3 -- DBOS gives each error of the step.
    "should_retry": lambda error: not isinstance(error, _REFUSALS),
}
# The steps that write the row. When one of them gives up, the workflow ends with the id that
# the row still has, and the task cannot do the action again. So each one tries for a day.
_ROW_RETRIES: StepOptions = {
    "retries_allowed": True,
    "interval_seconds": 10,
    "backoff_rate": 1,
    "max_attempts": 24 * 60 * 6,
}

_engine: AsyncEngine | None = None


def configure_apps_engine(engine: AsyncEngine | None) -> None:
    """Give web the apps database. With None, web has no app server."""
    global _engine
    _engine = engine


async def do_actions(actions: list[dict]) -> list[dict]:
    """Do ``actions`` for a run or a request, one after another, and give what ``run_action``
    gives for each one."""
    results = []
    for action in actions:
        with SetWorkflowID(_get_workflow_id(action)):
            handle = await DBOS.start_workflow_async(run_action, action)
        results.append(await handle.get_result())
    return results


async def enqueue_remaining(session: AsyncSession) -> None:
    """Enqueue the actions that nobody did. One that runs already does not run again,
    because its workflow has the same id."""
    if not _engine:
        return
    async with get_session(_engine) as apps_session:
        actions = await Action.list_saved_before(apps_session, datetime.now(UTC) - _WAIT_FOR_CALLER)
    for action in [action.dump() for action in actions]:
        options: EnqueueOptions = {
            "workflow_name": ACTION_WORKFLOW,
            "queue_name": TASK_QUEUE,
            "workflow_id": _get_workflow_id(action),
        }
        await enqueue_in_transaction(session, options, action)


async def delete_expired_receipts() -> None:
    if _engine:
        async with get_session(_engine) as session, session.begin():
            await session.execute(delete(Receipt).where(Receipt.expires_at < datetime.now(UTC)))


@DBOS.workflow(name=ACTION_WORKFLOW)
async def run_action(action: dict) -> dict:
    """Do ``action`` and delete its row. Give the ``run_id`` of a start, or the ``refusal`` as
    ``dump_error`` saves it. DBOS runs one id once, and after a restart of web it goes on after
    the last step that ended."""
    # The install imports the apps, which import this module.
    from .install import wait_until_connected  # noqa: PLC0415

    # Without the apps of the app server, web finds no workflow and no subscriber of them.
    await wait_until_connected()
    context.current_account_id.set(action["account_id"])
    # A run that a subscriber starts belongs to the person of the delivery too.
    delivery = action["delivery"]
    context.current_delivery.set(context.Delivery(**delivery) if delivery else None)
    if event := action["event"]:
        is_following_event.set(True)
        event_number.set(event["number"])
        current_cause.set(Cause(**event["cause"]) if event["cause"] else None)
    result = {}
    try:
        if run_id := await _do_action(action):
            result["run_id"] = run_id
    except _REFUSALS as error:
        logger.warning("Druks refused to %s: %s", describe_action(action), error)
        result["refusal"] = dump_error(error)
    except dbos_error.DBOSUnexpectedStepError:
        # The replay of the action itself does not fit. Another try cannot repair that.
        raise
    except dbos_error.DBOSMaxStepRetriesExceeded as error:
        # The last failure says why the action stops.
        await _save_failure(action, str(error.errors[-1]))
        return result
    except Exception as error:  # noqa: BLE001 — the next try can repair each other error
        await _save_failure(action, str(error))
        return result
    await _delete(action)
    return result


async def _do_action(action: dict) -> str | None:
    """Do ``action``, and give the run of a start."""
    name, fields = action["name"], action["fields"]
    # An event can come late. What it cancels or answers is from before the event.
    asked_at = action["event"]["published_at"] if action["event"] else action["saved_at"]
    asked_at = datetime.fromisoformat(asked_at)
    match action["op"]:
        case "start":
            workflow = find_workflow(name)
            caller = fields["caller"]
            context.current_schedule_id.set(caller["schedule_id"])
            context.current_schedule_item.set(caller["schedule_item"])
            context.current_conversation_id.set(caller["conversation_id"])
            # The app server saves no start that a person must confirm first.
            context.current_start_confirmed.set(True)
            if caller["conversation_id"]:
                await DBOS.run_step_async(
                    StepOptions(name="check_chat", **_RETRIES),
                    _check_chat,
                    caller["conversation_id"],
                )
            await check_start_input(workflow, fields["input"])
            return await workflow._start(
                fields["input"],
                subject=fields["subject"],
                subject_key=fields["subject_key"],
                account_id=fields["account_id"],
                new_run_id=fields["run_id"],
            )
        # A start that an event listed from a file.
        case "start_listed":
            start = fields["start"]
            if "reason" not in start:
                try:
                    await check_start_input(find_workflow(name), start["inputs"])
                except FatalError as error:
                    start = start | {"reason": str(error)}
            await file_steps.start_from_trigger([start], fields["trigger"])
        case "cancel":
            await DBOS.run_step_async(
                StepOptions(name="cancel", **_RETRIES),
                partial(
                    find_workflow(name)._cancel,
                    fields["subject"],
                    failure=fields["failure"],
                    started_before=asked_at,
                ),
            )
        # The read of the run is a checkpoint, and DBOS sends a message of a body one time.
        # With both in one step, a second try finds no run that waits.
        case "answer":
            run_id = await DBOS.run_step_async(
                StepOptions(name="answer.find", **_RETRIES),
                partial(
                    find_workflow(fields["kind"])._get_waiting_id,
                    fields["subject"],
                    name,
                    started_before=asked_at,
                ),
            )
            if run_id:
                await DBOS.send_async(run_id, message=fields["message"], topic=name)
        case "answer_gate":
            workflow = find_workflow(fields["kind"])

            async def find_parked_run() -> tuple[str, str]:
                async with step_session() as session:
                    run = await workflow._get_parked_run(
                        session, fields["subject"], name, asked_before=asked_at
                    )
                    return run.id, run.answer_key

            run_id, answer_key = await DBOS.run_step_async(
                StepOptions(name="answer_gate.find", **_RETRIES), find_parked_run
            )
            await DBOS.send_async(
                run_id, message=fields["reply"], topic=name, idempotency_key=answer_key
            )
        case "timer":

            async def set_timer() -> None:
                async with step_session() as session:
                    await enqueue_timer(session, name, account_id=action["account_id"], **fields)

            await DBOS.run_step_async(StepOptions(name="timer", **_RETRIES), set_timer)
        case "announce":
            await _announce(name, **fields)
        case op:
            raise FatalError(
                f"Druks does not know the action {op} of the app server. Run the same version of "
                "Druks in both."
            )


async def _check_chat(conversation_id: str) -> None:
    """Refuse a start from a chat whose agent was deleted. It is a checkpoint, so a delete
    after the start does not refuse the replay."""
    async with step_session() as session:
        if not (await session.get_one(Conversation, conversation_id)).is_active:
            raise PermissionDenied("This agent was deleted. Start a new chat with another agent.")


async def _announce(
    topic: str,
    *,
    facts: dict,
    subject: dict | None = None,
    key: str | None = None,
    app: str | None = None,
    owner: str | None = None,
) -> None:
    """Write the feed line of ``subject``, and tell the subscribers in web. A signal with no
    subject has no line."""

    async def record() -> None:
        async with step_session() as session:
            await Event.emit(
                session,
                type=topic,
                subject=subject,
                key=key,
                facts=facts,
                app=app,
                row_owner=owner,
            )

    async def notify() -> None:
        async with step_session():
            await publish(topic, **({"subject": subject} if subject else {}), **facts)

    if subject:
        await DBOS.run_step_async(StepOptions(name="announce", **_RETRIES), record)
    await DBOS.run_step_async(StepOptions(name="announce:propagate", **_RETRIES), notify)


async def _save_failure(action: dict, reason: str) -> None:
    """Keep the row for the next try. After a day, delete it and tell its account."""
    logger.warning("Druks could not %s: %s", describe_action(action), reason)

    async def count_try() -> bool:
        async with get_session(_engine) as session, session.begin():
            await session.execute(
                update(Action).where(Action.id == action["id"]).values(tries=action["tries"] + 1)
            )
        return datetime.now(UTC) - datetime.fromisoformat(action["saved_at"]) > GIVE_UP_AFTER

    is_over = await DBOS.run_step_async(StepOptions(name="count_try", **_ROW_RETRIES), count_try)
    if is_over:
        await notify_failure(
            action["account_id"],
            reason=ACTION_FAILED_REASON,
            body=f"Druks tried for a day and could not {describe_action(action)}: {reason}",
        )
        await _delete(action)
        logger.error(
            "Druks gave up after a day: it could not %s: %s", describe_action(action), reason
        )


async def notify_failure(account_id: str | None, *, reason: str, body: str) -> None:
    """Tell the account, or the default account for a webhook, which has none."""

    async def notify() -> None:
        async with step_session() as session:
            account = await Account.get_for_run(session, account_id)
            await notify_account(session, account.id, reason=reason, body=body, path="/events")

    await DBOS.run_step_async(StepOptions(name="notify", **_RETRIES), notify)


async def _delete(action: dict) -> None:
    async def delete_row() -> None:
        async with get_session(_engine) as session, session.begin():
            await session.execute(delete(Action).where(Action.id == action["id"]))

    await DBOS.run_step_async(StepOptions(name="delete", **_ROW_RETRIES), delete_row)


def _get_workflow_id(action: dict) -> str:
    # DBOS runs an id once, so each try after a failure has an id of its own.
    return f"{action['id']}:{action['tries']}" if action["tries"] else action["id"]


def describe_action(action: dict) -> str:
    """What the action does, for a person."""
    name, fields = action["name"], action["fields"]
    text = {
        "start": f"start {name}",
        "start_listed": f"start {name}",
        "cancel": f"cancel the runs of {name}",
        "answer": f"answer {fields.get('kind')} on {name}",
        "answer_gate": f"answer the question {name} of {fields.get('kind')}",
        "timer": f"set the timer of {name}",
        "announce": f"announce {name}",
    }.get(action["op"], action["op"])
    return f"{text} for the app {action['app']}" if action["app"] else text
