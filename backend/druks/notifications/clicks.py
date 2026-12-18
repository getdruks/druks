from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from druks.chat.forms import get_answer
from druks.notifications import constants, services
from druks.notifications.exceptions import InvalidChoiceError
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
    answers = escape(get_answer(notification.fields or [], notification.get_values(values)))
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
