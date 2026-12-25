from collections.abc import Callable

from dbos import DBOS
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.api.client import call_route
from druks.api.exceptions import get_refusal
from druks.chat.forms import get_answer
from druks.durable.engine import step_session
from druks.exceptions import LockHeldError, ObjectNotFound
from druks.locks import lock
from druks.notifications import constants, services
from druks.notifications.exceptions import ActionRefusedError, InvalidChoiceError, NotificationError
from druks.notifications.models import Notification


async def take_choice(
    session: AsyncSession,
    token: str,
    choice: str,
    *,
    user: str,
    account_id: str | None,
    values: dict,
    person: str,
    escape: Callable[[str], str],
) -> tuple[Notification, str]:
    """Answer the notification of ``token`` with the clicked ``choice``. Returns it with the
    words that take the place of its buttons. ``escape`` makes the person's answers plain
    words there. Back and Next of an ``ask`` step only keep the answers, and have no words."""
    if choice.startswith(constants.QUESTION_FIELD_PREFIX):
        notification, conversation, run = await services.get_open_notification(
            session, token, user_id=user
        )
        # Only the questions of a run show one at a time.
        if not run or choice not in [field["name"] for field in notification.fields or []]:
            raise InvalidChoiceError(
                f"This message has no question {choice!r}. Click a button of the message "
                "that shows the question now."
            )
        # The person of the chat answers its run as the chat's account.
        await services.check_answerer(
            session, run, conversation.account_id if conversation else account_id
        )
        await notification.keep_answers(values)
        # The edit of the message reads the answers in a session of its own.
        await session.commit()
        return notification, ""
    notification = await services.respond_to_notification(
        session,
        token,
        {"control": choice},
        user_id=user,
        account_id=account_id,
        values=values,
        has_inputs=True,
    )
    fields = notification.fields or []
    if notification.run_id and choice != "continue":
        # Only Approve saves a text that the person changed, so no other choice repeats one.
        fields = [
            field for field in fields if not field["name"].startswith(constants.EDIT_FIELD_PREFIX)
        ]
    answers = escape(get_answer(fields, notification.get_values(values)))
    if notification.fields and not notification.run_id:
        return notification, f"{person} answered:\n{answers}"
    outcome = f"{person} chose {notification.get_action(choice)['label']}."
    if answers:
        outcome += f"\n{answers}"
    return notification, outcome


async def check_action(
    session: AsyncSession, token: str, position: list[int], *, user: str, values: dict
) -> tuple[Notification, dict]:
    """The notification of the clicked action, and the answers in the inputs of its block.
    ``values`` holds the answers in every input of the message. Raises when the action
    cannot run."""
    prefix = constants.INPUT_ID_PREFIX.format(position=position[0])
    answers = {
        name.removeprefix(prefix): value
        for name, value in values.items()
        if name.startswith(prefix)
    }
    request = await services.get_action_request(
        session, token, position, user_id=user, values=answers
    )
    return request["notification"], answers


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
        raise ActionRefusedError(constants.ACTION_RUNNING_MESSAGE) from error
    except (NotificationError, ObjectNotFound) as error:
        raise ActionRefusedError(str(error)) from error
    raise ActionRefusedError(get_refusal(response)["message"])
