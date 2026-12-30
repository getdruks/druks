import logging
from datetime import datetime
from typing import TYPE_CHECKING

from dbos import DBOS, DebouncerClient, EnqueueOptions, StepOptions
from dbos import error as dbos_error
from sqlalchemy.ext.asyncio import AsyncSession

from druks.chat.models import Conversation
from druks.durable.constants import NOTIFICATIONS_QUEUE
from druks.durable.engine import enqueue_in_transaction, get_dbos_client, step_session
from druks.durable.models import Run
from druks.locks import lock
from druks.notifications import constants, exceptions
from druks.notifications.models import Notification
from druks.registry import channel_registry
from druks.services.exceptions import ServiceNotConnectedError
from druks.settings import get_settings

if TYPE_CHECKING:
    from druks.chat.channels.base import Channel

logger = logging.getLogger(__name__)

# Delivery has its own queue and workflow: a provider endpoint that fails must
# never retry or block a run's steps. The workflow must exist before
# DBOS.launch(). Druks registers the queue after the launch.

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
            await send_status(notification_id)
            return
        # Delivery runs after that session commits, so a refusal still counts the
        # attempt. The detached rows stay readable: sessions don't expire on commit.
        # The channel posts where the conversation lives, or where the account reads it, and
        # reads its grant here.
        async with step_session() as session:
            channel, conversation = await get_channel(session, notification)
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


async def send_status(notification_id: str) -> None:
    """Show the status with where its run stands: post its message, or edit the message
    that it has. One send of a status runs at a time. A status with no channel that can
    edit a message stays in Druks."""
    async with (
        lock(constants.STATUS_LOCK.format(status=notification_id)),
        step_session() as session,
    ):
        status = await session.get(Notification, notification_id)
        channel, conversation = await get_channel(session, status)
        if (
            channel
            and channel.has_editable_status
            and (status.message_id or not conversation or conversation.is_active)
        ):
            stack = await status.draw(await session.get(Run, status.run_id))
            if message_id := await channel.show_status(
                session,
                conversation=conversation,
                notification=status,
                body=stack.to_markdown(),
                blocks=[block.model_dump(mode="json", by_alias=True) for block in stack.blocks],
            ):
                await status.mark_delivered(message_id)


async def queue_status_send(status: Notification) -> None:
    """Queue a send of the status. DBOS joins the sends that come close together into one
    send, which shows the newest status."""
    options: EnqueueOptions = {
        "workflow_name": constants.SEND_WORKFLOW,
        "queue_name": NOTIFICATIONS_QUEUE,
    }
    sends = DebouncerClient(
        get_dbos_client(), options, debounce_timeout_sec=constants.STATUS_DELAY_LIMIT_SECONDS
    )
    await sends.debounce_async(status.id, constants.STATUS_DELAY_SECONDS, status.id)


@DBOS.workflow(name=constants.REFRESH_STATUS_WORKFLOW)
async def refresh_status(run_id: str) -> None:
    """Show the status of the run again, after a cancel or a retry changed where the run
    stands. A run that retries another takes the status of that run."""
    # A rerun shows the status once more, so the body needs no step.
    async with step_session() as session:
        if status := await Notification.get_status(session, run_id):
            run = await session.get(Run, run_id)
            await status.follow(run, state=run.state)
            await queue_status_send(status)


async def notify_account(
    session: AsyncSession,
    account_id: str,
    *,
    reason: str,
    body: str,
    path: str,
    run_id: str | None = None,
    subscription_id: str | None = None,
    profile_id: str | None = None,
) -> None:
    """Make a notification for the account and queue its send, in the session's
    transaction. The notification links to the dashboard page at ``path``."""
    endpoint = get_settings().urls.endpoint.rstrip("/")
    notification = await Notification.create(
        session,
        account_id=account_id,
        reason=reason,
        body=body,
        deep_link=f"{endpoint}{path}" if endpoint else None,
        run_id=run_id,
        subscription_id=subscription_id,
        profile_id=profile_id,
    )
    await queue_send(session, notification)


async def queue_send(session: AsyncSession, notification: Notification) -> None:
    """Queue the send of the notification, in the session's transaction."""
    options: EnqueueOptions = {
        "workflow_name": constants.SEND_WORKFLOW,
        "queue_name": NOTIFICATIONS_QUEUE,
        "workflow_id": f"{constants.SEND_WORKFLOW}:{notification.id}",
    }
    await enqueue_in_transaction(session, options, notification.id)


async def get_channel(
    session: AsyncSession, notification: Notification
) -> "tuple[type[Channel] | None, Conversation | None]":
    """The destination of a notification, including a deleted chat whose posted message
    still needs an edit. A notification with no conversation goes to its account."""
    if notification.conversation_id:
        conversation = await session.get(Conversation, notification.conversation_id)
        return conversation.channel, conversation
    return get_account_channel(), None


def get_account_channel() -> "type[Channel]":
    """The channel where each account gets its notifications."""
    (channel,) = [
        channel for channel in channel_registry.all() if channel.has_account_notifications
    ]
    return channel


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
                    await remove_buttons(session, notification)
                except (exceptions.DeliveryError, ServiceNotConnectedError) as error:
                    logger.warning("notification %s kept its buttons: %s", notification.id, error)


@DBOS.workflow(name=constants.APP_CHANGED_WORKFLOW)
async def tell_app_change(run_id: str, parked_at: str) -> None:
    """Tell the people of the question that the run parked on at ``parked_at`` that the app
    changed since: in each message with buttons, and in the chat that heard it in words."""
    # The chat service imports this module. Thus these imports cannot be at the top.
    from druks.chat.bots.service import report_app_change  # noqa: PLC0415
    from druks.chat.service import deliver  # noqa: PLC0415

    asked_at = datetime.fromisoformat(parked_at)

    async def _list() -> list[str]:
        async with step_session() as session:
            messages = await Notification.list_unanswered(session, run_id, asked_at)
            return [message.id for message in messages]

    async def _tell(notification_id: str) -> None:
        async with (
            lock(constants.NOTIFICATION_LOCK.format(run=run_id, notification=notification_id)),
            step_session() as session,
        ):
            notification = await session.get(Notification, notification_id)
            await notification.add_app_change()
            if notification.is_acknowledged or notification.last_error:
                return
            channel, conversation = await get_channel(session, notification)
            if notification.message_id:
                # A failed edit also takes the line off the row. The first click then tells
                # the person.
                await channel.update_question(
                    session, conversation=conversation, notification=notification
                )
            elif notification.attempts and not notification.delivered_at:
                # A send that already read the row posts the message without the line.
                raise exceptions.DeliveryError("the message is not posted yet")

    async def _report() -> str | None:
        async with step_session() as session:
            run = await session.get(Run, run_id)
            if run.conversation_id and run.input_request and run.input_requested_at == asked_at:
                return await report_app_change(session, run)

    for notification_id in await DBOS.run_step_async(
        StepOptions(name="notifications.app_changed.list"), _list
    ):
        try:
            await DBOS.run_step_async(
                StepOptions(name="notifications.app_changed.tell", **_SEND_RETRIES),
                _tell,
                notification_id,
            )
        except dbos_error.DBOSMaxStepRetriesExceeded as error:
            # The other messages still get the line when one edit fails.
            logger.warning(
                "notification %s does not say that the app changed: %s",
                notification_id,
                type(error.errors[-1]).__name__,
            )
    conversation_id = await DBOS.run_step_async(
        StepOptions(name="notifications.app_changed.report", **_SEND_RETRIES), _report
    )
    if conversation_id:
        await DBOS.start_workflow_async(deliver, conversation_id)


async def close_questions(session: AsyncSession, conversation_id: str) -> None:
    """Claim each open question of the conversation's agent, and queue the removal of
    its buttons, in the session's transaction."""
    for question in await Notification.list_open_questions(session, conversation_id):
        if await question.mark_acknowledged():
            options: EnqueueOptions = {
                "workflow_name": constants.CLOSE_QUESTION_WORKFLOW,
                "queue_name": NOTIFICATIONS_QUEUE,
                "workflow_id": f"{constants.CLOSE_QUESTION_WORKFLOW}:{question.id}",
            }
            await enqueue_in_transaction(session, options, question.id)


@DBOS.workflow(name=constants.CLOSE_QUESTION_WORKFLOW)
async def close_question(notification_id: str) -> None:
    """Take the buttons off the question's message once its send has ended."""
    await DBOS.get_result_async(f"{constants.SEND_WORKFLOW}:{notification_id}")
    async with step_session() as session:
        notification = await session.get(Notification, notification_id)
        if notification.message_id:
            try:
                await remove_buttons(session, notification)
            except (exceptions.DeliveryError, ServiceNotConnectedError) as error:
                logger.warning("notification %s kept its buttons: %s", notification.id, error)


async def remove_buttons(session: AsyncSession, notification: Notification) -> None:
    """Take the buttons off the notification's posted message, and say that its question
    is closed. The channel that posted the message edits it."""
    channel, conversation = await get_channel(session, notification)
    if channel:
        await channel.remove_buttons(session, conversation=conversation, notification=notification)
