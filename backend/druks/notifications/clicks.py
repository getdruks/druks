from collections.abc import Callable

from dbos import DBOS
from pydantic_core import to_json
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.api.client import call_route
from druks.api.exceptions import get_refusal
from druks.chat.constants import CLICK_ANSWER_MESSAGE
from druks.chat.forms import get_answer
from druks.chat.models import Conversation
from druks.chat.service import deliver
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.exceptions import LockHeldError, ObjectNotFound
from druks.locks import lock
from druks.notifications import constants, exceptions, services
from druks.notifications.models import Notification


async def get_agent_message(
    notification: Notification,
    conversation: Conversation | None,
    run: Run | None,
    ask: dict,
    choice: str,
    values: dict,
) -> str | None:
    """What the click on ``choice`` says to the agent of the chat, as the message of its
    person. A click on the question of the agent goes to the agent. So does a click on a
    control of a run that needs more, when its message shows no inputs: the channel of the
    chat has none, or the notification holds none. Every other click has no message."""
    if not conversation:
        return
    # Druks checks the answers before the claim. A wrong answer thus leaves the form open.
    if not run and notification.fields:
        return get_answer(notification.fields, values)
    label = notification.get_action(choice)["label"]
    if not run:
        return label
    if conversation.channel.has_inputs and notification.fields:
        return
    offered = await services.get_offered_control(ask, choice)
    if offered["note_required"] or ask["questions"]:
        return label
    return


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
    """Answer the notification of ``token`` with the clicked ``choice`` of ``user``, whose
    account is ``account_id``. In a chat, only its person answers, and only while they are
    linked to the chat's account. Returns the notification with the words that take the place
    of its buttons. ``escape`` makes the person's answers plain words there. Back
    and Next of an ``ask`` step only keep the answers, and have no words.

    ``values`` holds the answers in the inputs of the message, by field name. A form takes
    them only when its fields take them. The answers and the note of a run are those of the
    inputs that the notification holds. When it holds a note input, a control that needs a
    note takes no empty note."""
    notification, conversation, run = await services.get_open_notification(
        session, token, user_id=user
    )
    # A person can lose the sign-in that linked them to the chat's account.
    if conversation and account_id != conversation.account_id:
        raise exceptions.AnswerNotAllowedError(constants.CHAT_ACCOUNT_ONLY_MESSAGE)
    names = [field["name"] for field in notification.fields or []]
    if choice.startswith(constants.QUESTION_FIELD_PREFIX):
        # Only the questions of a run show one at a time.
        if not run or choice not in names:
            raise exceptions.InvalidChoiceError(
                f"This message has no question {choice!r}. Click a button of the message "
                "that shows the question now."
            )
        await services.check_answerer(session, run, account_id)
        await notification.keep_answers(values)
        # The edit of the message reads the answers in a session of its own.
        await session.commit()
        return notification, ""
    ask = {}
    if run:
        ask = await services.check_ask(run)
    elif not conversation or not (notification.actions or notification.fields):
        # Without a run, only the question of a chat's agent takes an answer.
        raise exceptions.InvalidChoiceError(constants.NO_ANSWER_MESSAGE)
    reply = {}
    kept = notification.get_values(values)
    message = await get_agent_message(notification, conversation, run, ask, choice, values)
    if message:
        if not await notification.mark_acknowledged():
            raise exceptions.AlreadyAcknowledgedError()
        await conversation.create_message(session, message)
        await session.commit()
        await DBOS.start_workflow_async(deliver, conversation.id)
        if not run and notification.fields:
            # The words are the answers that the agent got. A click can lack an input, and
            # the value that a field of a form holds is its default, not an answer.
            return notification, f"{person} answered:\n{escape(message)}"
    else:
        # The click answers the run, as an answer on the page of the question does.
        edits = {}
        if choice == "continue":
            # A channel can leave an empty input out of a click, so a text that the click
            # lacks is empty. The answer that the message kept is the text of the question.
            edits = {
                name.removeprefix(constants.EDIT_FIELD_PREFIX): values.get(name, "")
                for name in names
                if name.startswith(constants.EDIT_FIELD_PREFIX)
            }
        note = ""
        if constants.NOTE_FIELD in names:
            note = kept.get(constants.NOTE_FIELD, "").strip()
        reply = await services.validate_in_app_answer(
            session,
            run,
            account_id=account_id,
            control=choice,
            answers={
                name.removeprefix(constants.QUESTION_FIELD_PREFIX): value
                for name in names
                if name.startswith(constants.QUESTION_FIELD_PREFIX)
                and (value := kept.get(name, "").strip())
            },
            edits=edits,
            note=note,
            has_note_input=constants.NOTE_FIELD in names,
        )
        await services.answer_run(notification, run, reply)
        if conversation:
            await conversation.create_message(
                session,
                CLICK_ANSWER_MESSAGE.format(run=run.id, answer=to_json(reply).decode()),
                is_internal=True,
            )
    fields = notification.fields or []
    if run and choice != "continue":
        # Only Approve saves a text that the person changed, so no other choice repeats one.
        fields = [
            field for field in fields if not field["name"].startswith(constants.EDIT_FIELD_PREFIX)
        ]
    answers = escape(get_answer(fields, kept))
    outcome = f"{person} chose {notification.get_action(choice)['label']}."
    if changed_fields := reply.get("changed_fields"):
        labels = escape(", ".join(changed_fields.values()))
        outcome += f" The approval is not valid: {labels} changed while the question was open."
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
        raise exceptions.ActionRefusedError(constants.ACTION_RUNNING_MESSAGE) from error
    except (exceptions.NotificationError, ObjectNotFound) as error:
        raise exceptions.ActionRefusedError(str(error)) from error
    raise exceptions.ActionRefusedError(get_refusal(response)["message"])
