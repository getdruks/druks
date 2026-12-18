from typing import TYPE_CHECKING

from dbos import DebouncerClient, EnqueueOptions
from sqlalchemy.ext.asyncio import AsyncSession

from druks.chat.models import Conversation
from druks.durable.constants import NOTIFICATIONS_QUEUE
from druks.durable.engine import enqueue_in_transaction, get_dbos_client, step_session
from druks.durable.models import Run
from druks.locks import lock
from druks.notifications import constants
from druks.notifications.models import Notification
from druks.registry import channel_registry
from druks.settings import get_settings

if TYPE_CHECKING:
    from druks.chat.channels.base import Channel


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


async def notify_account(
    session: AsyncSession, account_id: str, *, reason: str, body: str, path: str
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
    (channel,) = [
        channel for channel in channel_registry.all() if channel.has_account_notifications
    ]
    return channel, None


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


async def remove_buttons(session: AsyncSession, notification: Notification) -> None:
    """Take the buttons off the notification's posted message, and say that its question
    is closed. The channel that posted the message edits it."""
    channel, conversation = await get_channel(session, notification)
    if channel:
        await channel.remove_buttons(session, conversation=conversation, notification=notification)
