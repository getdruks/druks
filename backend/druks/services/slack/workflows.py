from functools import partial

from dbos import DBOS

from druks.chat.channels.slack.delivery import deliver
from druks.durable.engine import step_session
from druks.locks import lock
from druks.notifications.constants import NOTIFICATION_LOCK
from druks.notifications.exceptions import ActionRefusedError
from druks.notifications.models import Notification
from druks.notifications.workflows import call_action

from .services import Slack


@DBOS.workflow(name="slack.run_action")
async def run_action(
    notification_id: str,
    position: list[int],
    *,
    values: dict,
    account_id: str,
    user: str,
    channel: str,
    message_ts: str,
    thread_ts: str,
) -> None:
    """Run the action that a person clicked, with ``values``, the answers in the inputs of
    its block. Then draw the message again, or show only that person why it did not run.
    DBOS tries only the edit and the reply again."""
    try:
        await call_action(
            notification_id, position, values=values, account_id=account_id, user=user
        )
    except ActionRefusedError as error:
        await explain_reason(channel, user=user, reason=str(error), thread_ts=thread_ts)
    else:
        await replace_buttons(notification_id, channel=channel, message_ts=message_ts, outcome="")


# DBOS runs a lone step as a workflow of its own. The click handler thus starts these two
# and does not wait for them.
@DBOS.step(name="slack.replace_buttons", retries_allowed=True, max_attempts=5)
async def replace_buttons(
    notification_id: str,
    *,
    channel: str,
    message_ts: str,
    outcome: str,
    question: str | None = None,
) -> None:
    """Edit the notification's message in Slack. ``outcome`` replaces its buttons and
    inputs. With no outcome, an open question keeps them. The message of an ``ask`` step
    then shows ``question``, or else its first question. A closed question keeps its
    message. The edit holds the lock of the message. It thus draws what an action of the
    message stored."""
    async with step_session() as session:
        notification = await session.get(Notification, notification_id)
    async with (
        lock(NOTIFICATION_LOCK.format(run=notification.run_id, notification=notification.id)),
        step_session() as session,
    ):
        notification = await session.get(Notification, notification_id)
        client = await Slack.get_client()
        edit = partial(
            deliver,
            client,
            channel,
            notification.body,
            session=session,
            account=await notification.get_account(session),
            blocks=notification.blocks,
            message_ts=message_ts,
            deep_link=notification.deep_link,
            question_offset=notification.question_offset,
        )
        if outcome:
            await edit(outcome=outcome)
        elif not notification.is_acknowledged:
            fields, actions = await notification.get_inputs(session, question=question)
            await edit(actions=actions, fields=fields, token=notification.correlation_token)


@DBOS.step(name="slack.explain_reason", retries_allowed=True, max_attempts=5)
async def explain_reason(channel: str, *, user: str, reason: str, thread_ts: str) -> None:
    """Show ``reason`` to the person who clicked, and to nobody else."""
    async with step_session() as session:
        client = await Slack.get_client()
        await deliver(
            client, channel, reason, session=session, account=None, user=user, thread_ts=thread_ts
        )
