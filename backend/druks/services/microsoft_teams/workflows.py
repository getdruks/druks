from dbos import DBOS

from druks.chat.channels.msteams.delivery import deliver_notification, get_personal_chat, post
from druks.durable.engine import step_session
from druks.locks import lock
from druks.notifications import exceptions
from druks.notifications.constants import NOTIFICATION_LOCK
from druks.notifications.models import Notification
from druks.notifications.workflows import call_action


@DBOS.workflow(name="msteams.run_action")
async def run_action(
    notification_id: str,
    position: list[int],
    *,
    values: dict,
    account_id: str,
    user: str,
    chat_id: str,
    activity_id: str,
) -> None:
    """Run the action that a person clicked, then draw its card again, or tell only that
    person why it did not run. DBOS tries only the edit and the reply again."""
    try:
        await call_action(
            notification_id, position, values=values, account_id=account_id, user=user
        )
    except exceptions.ActionRefusedError as error:
        await explain_reason(user, str(error))
    else:
        await replace_buttons(notification_id, chat_id=chat_id, activity_id=activity_id, outcome="")


# DBOS runs a lone step as a workflow of its own. The click handler thus starts these two
# and does not wait for them.
@DBOS.step(name="msteams.replace_buttons", retries_allowed=True, max_attempts=5)
async def replace_buttons(
    notification_id: str,
    *,
    chat_id: str,
    activity_id: str,
    outcome: str,
    question: str | None = None,
) -> None:
    """Replace the buttons of the card with the outcome, or show the selected question of an
    open ask. The lock makes the edit include the result of each action."""
    async with step_session() as session:
        notification = await session.get(Notification, notification_id)
    async with (
        lock(NOTIFICATION_LOCK.format(run=notification.run_id, notification=notification.id)),
        step_session() as session,
    ):
        notification = await session.get(Notification, notification_id)
        if outcome or not notification.is_acknowledged:
            await deliver_notification(
                session,
                notification,
                chat_id,
                activity_id=activity_id,
                outcome=outcome,
                question=question,
            )


@DBOS.step(name="msteams.explain_reason", retries_allowed=True, max_attempts=5)
async def explain_reason(user: str, reason: str) -> None:
    """Tell ``reason`` to the person who clicked, in their personal chat. Nobody else reads
    it there."""
    async with step_session():
        await post(await get_personal_chat(user), reason)
