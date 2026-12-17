import logging
from datetime import datetime

from dbos import DBOS, StepOptions
from dbos import error as dbos_error

from druks.accounts.models import Account
from druks.api.client import call_route
from druks.api.exceptions import get_refusal
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.exceptions import LockHeldError, ObjectNotFound
from druks.locks import lock
from druks.services.exceptions import ServiceNotConnectedError

from . import constants, exceptions, outbox, services
from .models import Notification

logger = logging.getLogger(__name__)

# Delivery retries on its own schedule, fully decoupled from run lifecycles: a
# flaky provider endpoint must never retry (or wedge) a run's steps, so the
# outbox gets its own queue + workflow instead of riding RUN_QUEUE. The
# workflow must exist before DBOS.launch(); the queue is registered after.

_SEND_RETRIES: StepOptions = {"retries_allowed": True, "max_attempts": 5}


@DBOS.workflow(name=constants.SEND_WORKFLOW)
async def send_notification(notification_id: str) -> None:
    async def _send() -> None:
        async with step_session() as session:
            notification = await session.get(Notification, notification_id)
            is_status = notification.reason == constants.STATUS_REASON
            # A duplicate enqueue or the replay of a completed send finds the
            # row delivered and stops. At-least-once: a crash after the send but
            # before this step checkpoints re-posts once on recovery — the click
            # side is idempotent, so a duplicate message is the accepted cost. A
            # status sends each time, to show what changed.
            if notification.delivered_at and not is_status:
                return
            notification.attempts += 1
        if is_status:
            await outbox.send_status(notification_id)
            return
        # Delivery runs after that session commits, so a refusal still counts the
        # attempt. The detached rows stay readable: sessions don't expire on commit.
        # The channel posts where the conversation lives, or where the account reads it, and
        # reads its grant here.
        async with step_session() as session:
            channel, conversation = await outbox.get_channel(session, notification)
            # An account that reads the channel nowhere gets no message: the bell has the
            # notification.
            if channel and (not conversation or conversation.is_active):
                message_id = await channel.post_buttons(
                    session, conversation=conversation, notification=notification
                )
            else:
                return
        # Kept so that Druks can close the message when its question ends without a click,
        # and so that a chat's agent knows its question in the thread as its own.
        async with step_session() as session:
            await (await session.get(Notification, notification_id)).mark_delivered(message_id)

    try:
        await DBOS.run_step_async(
            StepOptions(name="notifications.send.deliver", **_SEND_RETRIES), _send
        )
    except Exception as error:
        if isinstance(error, dbos_error.DBOSMaxStepRetriesExceeded):
            error = error.errors[-1]
        # An unexpected error's text can quote the request; the class name alone is
        # always safe.
        reason = (
            str(error)
            if isinstance(error, (exceptions.NotificationError, ServiceNotConnectedError))
            else type(error).__name__
        )

        async def _mark_failed() -> None:
            async with step_session() as session:
                await (await session.get(Notification, notification_id)).mark_failed(reason)

        # Terminal: record the failure and return normally — re-raising would
        # put the workflow into perpetual DBOS recovery for a dead endpoint.
        await DBOS.run_step_async(StepOptions(name="notifications.send.mark_failed"), _mark_failed)


@DBOS.workflow(name=constants.REFRESH_STATUS_WORKFLOW)
async def refresh_status(run_id: str) -> None:
    """Show the status of the run again, after a cancel or a retry changed where the run
    stands. A run that retries another takes the status of that run."""
    # A rerun shows the status once more, so the body needs no step.
    async with step_session() as session:
        if status := await Notification.get_status(session, run_id):
            run = await session.get(Run, run_id)
            await status.follow(run, state=run.state)
            await outbox.queue_status_send(status)


@DBOS.workflow(name=constants.CLOSE_WORKFLOW)
async def close_notifications(run_id: str, parked_at: str) -> None:
    # The claims make a rerun redo only the messages still open, so the body needs no step.
    async with step_session() as session:
        notification_ids = [
            notification.id
            for notification in await Notification.list_open(
                session, run_id, datetime.fromisoformat(parked_at)
            )
        ]
    for notification_id in notification_ids:
        async with (
            lock(constants.NOTIFICATION_LOCK.format(run=run_id, notification=notification_id)),
            step_session() as session,
        ):
            notification = await session.get(Notification, notification_id)
            if await notification.mark_acknowledged():
                # The other messages still close when one edit fails.
                try:
                    await outbox.remove_buttons(session, notification)
                except (exceptions.DeliveryError, ServiceNotConnectedError) as error:
                    logger.warning("notification %s kept its buttons: %s", notification.id, error)


@DBOS.workflow(name=constants.CLOSE_QUESTION_WORKFLOW)
async def close_question(notification_id: str) -> None:
    """Take the buttons off the question's message once its send has ended."""
    await DBOS.get_result_async(f"{constants.SEND_WORKFLOW}:{notification_id}")
    async with step_session() as session:
        notification = await session.get(Notification, notification_id)
        if notification.message_id:
            try:
                await outbox.remove_buttons(session, notification)
            except (exceptions.DeliveryError, ServiceNotConnectedError) as error:
                logger.warning("notification %s kept its buttons: %s", notification.id, error)


@DBOS.step(name="notifications.call_action")
async def call_action(
    notification_id: str, position: list[int], *, values: dict, account_id: str, user: str
) -> None:
    """Call the route of the action at ``position`` in the notification's blocks as the
    account, with ``values``. Then store the line that replaces the action. The call holds
    the notification's lock, and checks the action again under it. Raises ActionRefusedError
    with what the person who clicked reads."""
    async with step_session() as session:
        notification = await session.get(Notification, notification_id)
    try:
        async with lock(
            constants.NOTIFICATION_LOCK.format(
                run=notification.run_id, notification=notification.id
            ),
            blocking=False,
        ):
            async with step_session() as session:
                request = await services.get_action_request(
                    session, notification.correlation_token, position, user_id=user, values=values
                )
            response = await call_route(
                request["method"], request["path"], json=request["body"], account_id=account_id
            )
            if response.is_success:
                async with step_session() as session:
                    account = await session.get(Account, account_id)
                    notification = await session.get(Notification, notification_id)
                    await notification.mark_action_run(position, username=account.username)
                return
    except LockHeldError as error:
        raise exceptions.ActionRefusedError(constants.ACTION_RUNNING_MESSAGE) from error
    except (exceptions.NotificationError, ObjectNotFound) as error:
        raise exceptions.ActionRefusedError(str(error)) from error
    raise exceptions.ActionRefusedError(get_refusal(response)["message"])
