import logging
import secrets
import string

from dbos import DBOS, SetEnqueueOptions, SetWorkflowAttributes, SetWorkflowID, StepOptions
from pydantic_core import to_json
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.enums import AccountKind
from druks.agents.models import Agent
from druks.chat.constants import (
    PARKED_APP_CHANGED_MESSAGE,
    PARKED_BUTTONS_MESSAGE,
    PARKED_FOR_APPROVER_MESSAGE,
    PARKED_FOR_REVIEW_MESSAGE,
    PARKED_MESSAGE,
    PARKED_WITH_SUMMARY_MESSAGE,
)
from druks.chat.enums import BotAccess, MessageState, PauseSignal
from druks.chat.models import Conversation
from druks.chat.service import deliver, report_run
from druks.durable.constants import PAUSE_QUEUE
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.durable.reads import read_ask
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.registry import get_app
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret

from .constants import (
    ADMIN_ADDED_MESSAGE,
    ONE_TIME_CODE_LENGTH,
    ONE_TIME_CODE_TTL_SECONDS,
    OPERATOR_PAIRED_MESSAGE,
    PAUSE_SECONDS,
    PAUSE_TOPIC,
    PAUSED_MESSAGE,
    QUESTION_MESSAGE,
    TAKEN_OVER_MESSAGE,
)

logger = logging.getLogger(__name__)


async def get_bot_connection(session: AsyncSession, connection_id: str) -> VaultSecret | None:
    """A live connection of an app's Bot."""
    connection = await session.get(VaultSecret, connection_id)
    if (
        connection
        and connection.kind == SecretKind.SESSION
        and connection.is_live
        and connection.account.kind == AccountKind.BOT
        and "app" in connection.identity
    ):
        return connection
    return


async def create_one_time_code(connection: VaultSecret, account_id: str) -> str:
    """A one-time phone proof code, owned by the signed-in operator. Each code has its own
    key, so two people can pair with one number at the same time."""
    while True:
        code = "".join(secrets.choice(string.digits) for _ in range(ONE_TIME_CODE_LENGTH))
        # ``nx`` refuses a code that is already open, so two open codes of a number never match.
        if await get_client().set(
            f"chat:{connection.id}:one-time-code:{code}",
            account_id,
            ex=ONE_TIME_CODE_TTL_SECONDS,
            nx=True,
        ):
            return code


async def redeem_one_time_code(connection: VaultSecret, text: str) -> str | None:
    """Consume a matching code and return its operator account id."""
    code = text.strip()
    # Only a text with the form of a code names a key. No other message reaches Redis.
    if len(code) == ONE_TIME_CODE_LENGTH and code.isascii() and code.isdigit():
        account_id = await get_client().getdel(f"chat:{connection.id}:one-time-code:{code}")
        if account_id:
            return account_id.decode()


async def add_admin(session: AsyncSession, connection: VaultSecret, user: dict) -> Conversation:
    """Send the number's questions to this person from now on, and greet them through
    the admin's agent. The person shares the admin account with the number's phone."""
    admin = {
        "account_id": connection.identity["admin"]["account_id"],
        "user_id": user["user_id"],
        "name": user["user_name"],
    }
    connection.identity = {**connection.identity, "admin": admin}
    conversation = await Conversation.get_or_create_for_user(
        session, connection, admin["account_id"], **user
    )
    await conversation.create_message(session, ADMIN_ADDED_MESSAGE, is_internal=True)
    return conversation


async def get_or_create_admin_conversation(
    session: AsyncSession, conversation: Conversation
) -> Conversation:
    """Where Druks writes to the admin of the conversation's number: the chat of the
    person who sent the one-time code, or else the phone's chat with itself."""
    identity = conversation.connection.identity
    return await Conversation.get_or_create_for_user(
        session,
        conversation.connection,
        identity["admin"]["account_id"],
        source=conversation.source,
        user_id=identity["admin"].get("user_id") or identity["user_id"],
        user_name="",
        user_phone="",
        thread_id="",
    )


async def route_message(
    session: AsyncSession,
    connection: VaultSecret,
    user: dict,
    *,
    body: str,
    key: str,
    is_from_phone: bool,
    is_self_chat: bool,
) -> Conversation | None:
    """The conversation that a channel's message goes to, or none when the message is
    for no agent. The only text Druks reads is an open one-time code."""
    bot = get_app(connection.identity["app"]).bot
    if bot.access == BotAccess.PRIVATE:
        # The linked phone pairs through its chat with itself. Its messages to other
        # people reach no agent.
        if is_from_phone and not is_self_chat:
            return
        if account_id := await redeem_one_time_code(connection, body):
            connection.identity = {
                **connection.identity,
                "operators": {**connection.identity["operators"], user["user_id"]: account_id},
            }
            conversation = await Conversation.get_or_create_for_user(
                session, connection, account_id, **user
            )
            await conversation.create_message(session, OPERATOR_PAIRED_MESSAGE, is_internal=True)
            await session.commit()
            await DBOS.start_workflow_async(deliver, conversation.id)
            return
        if account_id := connection.identity["operators"].get(user["user_id"]):
            return await Conversation.get_or_create_for_user(
                session, connection, account_id, **user
            )
        return
    admin = connection.identity["admin"]
    if is_from_phone:
        if is_self_chat:
            # The phone's chat with itself is an admin chat.
            return await Conversation.get_or_create_for_user(
                session, connection, admin["account_id"], **user
            )
        # A message from the phone to the admin is not a chat that the admin takes over.
        if user["user_id"] != admin.get("user_id"):
            await take_over(session, connection, user, body, key)
        return
    if await redeem_one_time_code(connection, body):
        conversation = await add_admin(session, connection, user)
        await session.commit()
        await DBOS.start_workflow_async(deliver, conversation.id)
        return
    # The person who sent the one-time code talks under the admin account, and everyone
    # else under the bot account.
    if user["user_id"] == admin.get("user_id"):
        return await Conversation.get_or_create_for_user(
            session, connection, admin["account_id"], **user
        )
    identity = connection.identity
    # A number linked before numbers could close holds no is_open, and answers anyone.
    if identity.get("is_open", True) or user["user_phone"] in identity["test_phones"]:
        return await get_or_create_bot_conversation(session, connection, user)
    logger.info("Closed number %s ignores a message from %s.", connection.id, user["user_id"])


async def get_or_create_bot_conversation(
    session: AsyncSession, connection: VaultSecret, user: dict
) -> Conversation:
    """The chat of a person who writes to a public number, under the bot account. The
    number's agent answers it, or else the Bot alone."""
    agent = await Agent.get_for_number(session, connection.id)
    return await Conversation.get_or_create_for_user(
        session, connection, connection.account_id, **user, agent_id=agent.id if agent else None
    )


async def get_thread_conversation(
    session: AsyncSession, connection: VaultSecret, user: dict, *, sender_account_id: str | None
) -> Conversation | None:
    """The conversation of a thread message for the Bot, or none. A paired phone and the
    admin write under their own account, which opens their conversation there. On a
    public number, the admin's conversation turns the thread on, and everyone else in it
    then writes under the bot account."""
    if sender_account_id:
        return await Conversation.get_or_create_for_user(
            session, connection, sender_account_id, **user
        )
    bot = get_app(connection.identity["app"]).bot
    if bot.access == BotAccess.PUBLIC and await Conversation.get_for_thread(
        session,
        connection,
        account_id=connection.identity["admin"]["account_id"],
        thread_id=user["thread_id"],
    ):
        identity = connection.identity
        if identity.get("is_open", True) or user["user_phone"] in identity["test_phones"]:
            return await get_or_create_bot_conversation(session, connection, user)
        logger.info("Closed number %s ignores a tag from %s.", connection.id, user["user_id"])
    return


async def take_over(
    session: AsyncSession, connection: VaultSecret, user: dict, body: str, key: str
) -> None:
    """Keep what the number's phone sent for the agent, and pause the chat. Each
    message from the phone restarts the pause's clock."""
    conversation = await get_or_create_bot_conversation(session, connection, user)
    body = TAKEN_OVER_MESSAGE.format(body=body)
    await conversation.create_message(session, body, is_internal=True, source_id=key)
    await session.commit()
    if pause_id := await conversation.get_pause_id(session):
        await DBOS.send_async(pause_id, PauseSignal.EXTEND, topic=PAUSE_TOPIC)
    else:
        # The typed message names the pause, and the conversation holds one open pause.
        with (
            SetWorkflowID(key),
            SetWorkflowAttributes({"paused_conversation_id": conversation.id}),
            SetEnqueueOptions(
                deduplication_id=f"chat.pause:{conversation.id}",
                duplication_policy="return-existing",
            ),
        ):
            await DBOS.enqueue_workflow_async(PAUSE_QUEUE, pause, conversation.id)


@DBOS.workflow(name="chat.pause")
async def pause(conversation_id: str) -> None:
    """Hold the chat's turns while a person answers it from the number's phone. The
    pause ends when the phone stays quiet for a time, or when the admin resumes the chat."""
    admin_id = await DBOS.run_step_async(
        StepOptions(name="chat.pause.report"), report_pause, conversation_id
    )
    if admin_id:
        await DBOS.start_workflow_async(deliver, admin_id)
    while await DBOS.recv_async(PAUSE_TOPIC, timeout_seconds=PAUSE_SECONDS) == PauseSignal.EXTEND:
        continue


async def report_pause(conversation_id: str) -> str | None:
    """Report the pause to the number's admin. Returns the admin's conversation."""
    async with step_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        if not conversation.is_active:
            logger.info(
                "Druks does not report the pause of deleted conversation %s.", conversation_id
            )
            return
        admin = await get_or_create_admin_conversation(session, conversation)
        body = PAUSED_MESSAGE.format(
            user_name=conversation.user_name,
            user_id=conversation.user_id,
            conversation=conversation.id,
            hours=PAUSE_SECONDS // 3600,
        )
        await admin.create_message(session, body, is_internal=True)
        return admin.id


async def resume(session: AsyncSession, conversation: Conversation) -> bool:
    """End the chat's pause before it ends by itself. Its saved messages go into its
    next turn."""
    if pause_id := await conversation.get_pause_id(session):
        await DBOS.send_async(pause_id, PauseSignal.RESUME, topic=PAUSE_TOPIC)
        return True
    return False


async def ask_for_answer(session: AsyncSession, run: Run) -> str | None:
    """Ask for the answer a parked run that a chat started waits on. When only another
    account may answer, an operator's chat hears whom the run waits for, and a Bot's chat
    hears only that it waits for a review. Otherwise a number's admin decides for the
    number's chats, and any other chat hears the ask itself. There, an operator's chat also
    hears the address of the run's page and a request to summarize the run's artifact.
    Returns the conversation to deliver."""
    if not run.input_request:
        return
    conversation = await session.get(Conversation, run.conversation_id)
    if not conversation.is_active:
        logger.info(
            "Druks does not ask for the answer of run %s in deleted conversation %s.",
            run.id,
            conversation.id,
        )
        return
    request = to_json(await read_ask(session, run)).decode()
    if not run.is_answerable_by(conversation.account):
        if conversation.account.kind == AccountKind.OPERATOR:
            approver = run.input_request["approver"]
            body = PARKED_FOR_APPROVER_MESSAGE.format(
                run=run.id, approver=approver, request=request
            )
            outcome = f"waits for an answer from {approver}"
        else:
            # A Bot serves people outside Druks. They read neither the ask nor the
            # approver, whose username can be an email address.
            body = PARKED_FOR_REVIEW_MESSAGE.format(run=run.id)
            outcome = "waits for someone else's answer"
        return await report_run(session, run, body, outcome=outcome)
    if not conversation.admin_account_id:
        if conversation.account.kind == AccountKind.OPERATOR:
            link = run.get_link()
            page = f" Give them the address of the run's page: {link}" if link else ""
            body = PARKED_WITH_SUMMARY_MESSAGE.format(run=run.id, request=request, page=page)
        else:
            body = PARKED_MESSAGE.format(run=run.id, request=request)
        return await report_run(session, run, body, outcome="waits for your answer")
    admin = await get_or_create_admin_conversation(session, conversation)
    body = QUESTION_MESSAGE.format(
        run=run.id,
        parked_at=run.input_requested_at.isoformat(),
        user_name=conversation.user_name,
        user_id=conversation.user_id,
        request=request,
    )
    await admin.create_message(session, body, is_internal=True)
    return admin.id


async def report_app_change(session: AsyncSession, run: Run) -> str | None:
    """Say in the chat that heard the ask of a parked run from its agent that the app changed
    since. A person who only waits for the answer of another account hears nothing, and a
    message with buttons says it itself. Returns the conversation to deliver."""
    conversation = await session.get(Conversation, run.conversation_id)
    if not conversation.is_active or not run.is_answerable_by(conversation.account):
        return
    messages = await Notification.list_unanswered(session, run.id, run.input_requested_at)
    if any(message.conversation_id == conversation.id for message in messages):
        return
    body = PARKED_APP_CHANGED_MESSAGE.format(run=run.id)
    if not conversation.admin_account_id:
        return await report_run(
            session, run, body, outcome="waits for your answer, and its app changed since"
        )
    admin = await get_or_create_admin_conversation(session, conversation)
    await admin.create_message(session, body, is_internal=True)
    return admin.id


async def request_approval(session: AsyncSession, run: Run) -> None:
    """Keep the approval that a parked run waits on for the next turn of the chat that
    started it, when the chat's thread holds its buttons. The buttons ask the person, so
    no turn starts now."""
    conversation = await session.get(Conversation, run.conversation_id)
    if not conversation.is_active:
        logger.info(
            "Druks does not ask for the approval of run %s in deleted conversation %s.",
            run.id,
            conversation.id,
        )
        return
    request = to_json(await read_ask(session, run)).decode()
    await conversation.create_message(
        session,
        PARKED_BUTTONS_MESSAGE.format(run=run.id, request=request),
        is_internal=True,
        state=MessageState.DEFERRED,
    )
