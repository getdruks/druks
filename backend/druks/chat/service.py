import asyncio
import base64
import hashlib
import json
import logging
import secrets
import shlex
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from datetime import datetime, timedelta
from operator import attrgetter
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import asyncssh
import pydantic
from dbos import DBOS, DebouncerClient, EnqueueOptions, StepOptions
from pydantic_core import to_json
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.context import current_key_scope, current_start_confirmed
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.enums import LessonState
from druks.agents.models import Lesson
from druks.browser.constants import SIGN_IN_TOOL
from druks.browser.exceptions import BrowserCardAnsweredError
from druks.browser.models import BrowserPermission, BrowserProfile
from druks.durable.constants import NOTIFICATIONS_QUEUE, TASK_QUEUE
from druks.durable.engine import enqueue_in_transaction, get_dbos_client, step_session
from druks.durable.models import Run
from druks.durable.schemas import WorkflowStart
from druks.exceptions import ObjectNotFound, ValidationError
from druks.files.constants import MAX_UPLOAD_BYTES
from druks.files.datastructures import File
from druks.files.storage import get_file_storage
from druks.harnesses.artifacts import normalize_token_usage
from druks.harnesses.config import (
    AgentConfig,
    check_billing,
    get_agent_execution,
    get_config,
    has_credential,
)
from druks.harnesses.exceptions import (
    AgentConfigError,
    HarnessAuthError,
    HarnessNotConnectedError,
    Retry,
)
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.registry import get_harness, get_harnesses
from druks.locks import lock
from druks.mcp.enums import AllowedTools, Toolkit
from druks.mcp.exceptions import ToolCallRefused
from druks.mcp.helpers import get_bearer_token_env_var
from druks.mcp.inbound import get_druks_account_token, get_druks_mcp_server
from druks.mcp.server import (
    current_tool_call,
    get_chat_command,
    get_tool_name,
    run_tool,
)
from druks.models import Base
from druks.notifications.constants import RUN_FINISHED_REASON
from druks.notifications.models import Notification
from druks.notifications.outbox import (
    close_questions,
    get_account_channel,
    notify_account,
    queue_send,
)
from druks.prompts import render_prompt
from druks.redis import get_client
from druks.registry import get_app, iter_apps, service_registry
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import McpServer
from druks.sandbox.exceptions import HostGone
from druks.sandbox.host import Host
from druks.sandbox.layout import get_remote_home, get_work_root
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.sandbox.templates import get_template_id
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.sign_ins import list_connections, list_sign_ins
from druks.settings import get_settings
from druks.user_settings.datastructures import list_efforts_down_from
from druks.user_settings.models import InstallationSettings
from druks.workspaces import Workspace

from .bots.base import Bot
from .bots.constants import ADMIN_PROMPT, ADMIN_TOOLS, THREAD_PROMPT, THREAD_TOOLS
from .bridge import Bridge
from .constants import (
    AUTH_INTERRUPTED_MESSAGE,
    BRIDGE_SETTLED_STATUSES,
    BROWSER_ALLOWED_MESSAGE,
    BROWSER_CARD_PAGE,
    CANCEL_TURNS_WORKFLOW,
    CANCELLED_MESSAGE,
    CHAT_KEY_NAME,
    CONFIRMATIONS,
    CONVERSATION_HEADER,
    DELIVER_REPLY_WORKFLOW,
    DELIVERY_FAILED_MESSAGE,
    FAILURE_MESSAGE,
    INTERNAL_MESSAGES_PROMPT,
    INTERRUPTED_MESSAGE,
    LESSON_ACCEPT_QUESTION,
    LESSON_ACCEPTED_MESSAGE,
    LESSON_DECIDED_MESSAGE,
    LESSON_DECLINED_MESSAGE,
    LESSON_NOTICE_CLAIM_KEY,
    LESSON_NOTICE_CLAIM_SECONDS,
    LESSON_NOTICE_MESSAGE,
    LESSON_ON_PAGE_MESSAGE,
    LESSON_OUTSIDE_MESSAGE,
    LESSON_OUTSIDE_ON_PAGE_MESSAGE,
    LESSON_OUTSIDE_SERVER,
    LESSON_OUTSIDE_TOOL,
    LESSON_OWNER_DECIDES_MESSAGE,
    LESSON_OWNER_HAS_IT_MESSAGE,
    LESSON_PAGE_LINK,
    LESSON_PROPOSAL_MESSAGE,
    LESSON_REPLACES_MESSAGE,
    LESSON_REVIEW_QUIET_SECONDS,
    LESSON_REVIEW_WAIT_LIMIT_SECONDS,
    LESSON_REVIEW_WORKFLOW,
    LESSON_SEND_FLAGGED_QUESTION,
    LESSON_SEND_QUESTION,
    LESSON_SENT_MESSAGE,
    LESSON_WITHDRAWN_MESSAGE,
    MAX_UNCONFIRMED_STARTS,
    MODEL_MESSAGE,
    NAMING_PROMPT,
    NO_ANSWER_MESSAGE,
    NO_RESULT_MESSAGE,
    NO_RESULT_ON_SUBJECT_MESSAGE,
    ONBOARDING_PROMPT,
    PERSON_BEGIN,
    PERSON_END,
    POST_CANCEL_WORKFLOW,
    QUOTA_RESUMED_MESSAGE,
    QUOTA_WAIT_MESSAGE,
    REFUSED_RUN_MESSAGE,
    RESULT_MESSAGE,
    START_CLAIM_KEY,
    START_CLAIM_SECONDS,
    START_QUESTION_LIMIT,
    START_RESULTS_MESSAGE,
    TIME_MESSAGE,
    TOOLS_CARD_PAGE,
    TRANSCRIPTION_FAILED_MESSAGE,
    UNKNOWN_START_MESSAGE,
    USAGE_LIMIT_INTERRUPTED_MESSAGE,
    VOICE_NOTE_MARKER,
)
from .enums import ConversationKind, MessageRole, MessageState
from .exceptions import (
    ChatAgentRefusedError,
    ChatBridgeError,
    ChatHarnessError,
    ChatHarnessNotConnectedError,
    ChatSandboxGone,
    StartConfirmationRequired,
    TranscriptionError,
)
from .models import Conversation, Message
from .services import SpeechToText

logger = logging.getLogger(__name__)


def events_key(conversation_id: str) -> str:
    return f"chat:{conversation_id}:events"


def question_key(conversation_id: str, message_id: str) -> str:
    """The key that holds the question of the turn of ``message_id`` until the turn ends."""
    return f"chat:{conversation_id}:question:{message_id}"


def unconfirmed_starts_key(conversation_id: str, message_id: str) -> str:
    """The key that holds what the turn of ``message_id`` asks the person to start, until
    the turn ends."""
    return f"chat:{conversation_id}:unconfirmed-starts:{message_id}"


async def check_start_confirmation(
    session: AsyncSession, conversation: Conversation | None, *, question: str
) -> None:
    """Refuse a start by a chat's agent until the person confirms it. Druks asks them
    ``question`` when the turn ends."""
    if not conversation:
        # An agent has the key of its box, so it left out the header of its chat.
        if current_key_scope.get():
            raise StartConfirmationRequired("Nothing started. Use this tool from a chat.")
        return
    if conversation.workflows_need_confirmation and not current_start_confirmed.get():
        await keep_start(session, conversation, question)
        raise StartConfirmationRequired(
            "Nothing started. Druks asks the person to confirm when your turn ends. Its "
            "question takes the place of a question of yours. End your turn now, and never say "
            "that it runs."
        )


async def keep_start(session: AsyncSession, conversation: Conversation, question: str) -> None:
    """Keep the tool that runs now and its arguments, with the question, until the turn
    ends."""
    tool_call = current_tool_call.get()
    message = await conversation.get_unanswered_message(session)
    if not tool_call or not message or message.state != MessageState.DELIVERED:
        raise StartConfirmationRequired(
            "Nothing started. Call the tool of the Druks MCP server during a turn."
        )
    tool, arguments = tool_call
    start = {"tool": tool, "arguments": arguments}
    key = unconfirmed_starts_key(conversation.id, message.id)
    redis = get_client()
    # An agent can use several tools at the same time.
    async with lock(f"{key}:lock"):
        entries = [json.loads(entry) for entry in await redis.lrange(key, 0, -1)]
        if start in [entry["start"] for entry in entries]:
            return
        if len(entries) == MAX_UNCONFIRMED_STARTS:
            raise StartConfirmationRequired(
                f"Nothing started. One question holds {MAX_UNCONFIRMED_STARTS} starts. End your "
                "turn, and use this tool again after the person answers."
            )
        await redis.rpush(key, json.dumps({"start": start, "question": question}))
        await redis.expire(key, SANDBOX_HOST_LEASE_SECONDS)


def blocks_key(conversation_id: str, message_id: str) -> str:
    """The key that holds the blocks that the turn of ``message_id`` shows until the turn
    ends."""
    return f"chat:{conversation_id}:blocks:{message_id}"


async def publish(conversation_id: str, event: dict) -> None:
    key = events_key(conversation_id)
    async with get_client().pipeline(transaction=True) as transaction:
        transaction.xadd(key, {"event": json.dumps(event)})
        transaction.expire(key, SANDBOX_HOST_LEASE_SECONDS)
        await transaction.execute()


async def send_assistant_message(
    session: AsyncSession, conversation: Conversation, message: Message
) -> None:
    """Send an assistant message to where the conversation lives, and show it in the
    web chat. A source that refuses it only logs, so the caller goes on."""
    # A person can delete the chat after the caller saved the message.
    await session.refresh(conversation, ["deleted_at"])
    if not conversation.is_active:
        logger.info(
            "Druks does not send message %s to deleted conversation %s.",
            message.id,
            conversation.id,
        )
        return
    # It sends while a person answers the chat from the phone too: nothing sends a held
    # message later.
    channel = conversation.channel
    if channel and channel.has_turns:
        try:
            await channel.send_reply(session, conversation, message)
        except Exception:
            logger.exception("Message %s did not reach its source.", message.id)
    await publish(conversation.id, {"type": "messages"})


async def get_agent(
    session: AsyncSession,
    conversation: Conversation,
    *,
    sign_ins: Sequence[dict] = (),
    lessons: Sequence[Lesson] = (),
) -> tuple[str, str, AllowedTools]:
    """The conversation's agent: its Bot's id, its system prompt, and the tools its key
    allows. ``sign_ins`` are the facts of ``list_sign_ins``, for an operator. ``lessons``
    are the saved agent's accepted lessons, which follow its instructions."""
    account_type = conversation.account.kind
    bot = _get_bot(conversation)
    template = bot.prompt
    if account_type == AccountKind.BOT_ADMIN:
        template = ADMIN_PROMPT
    is_shared_thread = bool(conversation.thread_id) and conversation.channel.has_readable_threads
    usable_apps = await conversation.account.list_usable_apps()
    browser_profiles = []
    # A bot's turn cannot open a browser profile.
    if account_type == AccountKind.OPERATOR:
        browser_profiles = await BrowserProfile.list_for_account(session, conversation.account)
    context = {
        "source": conversation.source,
        "thread_id": conversation.thread_id,
        "is_shared_thread": is_shared_thread,
        "workflows_need_confirmation": conversation.workflows_need_confirmation,
        "sign_ins": sign_ins,
        "browser_profiles": browser_profiles,
        "apps": [app for app in usable_apps if app.description and not app.builtin],
        "unusable_apps": [app for app in iter_apps() if app not in usable_apps],
    }
    if conversation.connection:
        context.update(await conversation.channel.get_prompt_context(session, conversation))
    prompt = await render_prompt(template, **context)
    if context["is_shared_thread"] and account_type in (AccountKind.BOT, AccountKind.BOT_ADMIN):
        prompt = f"{prompt}\n\n{THREAD_PROMPT}"
    if conversation.agent:
        prompt = f"{prompt}\n\n{await conversation.agent.get_prompt(lessons)}"
    if conversation.kind == ConversationKind.ONBOARDING:
        instruction = await render_prompt(
            ONBOARDING_PROMPT, account=conversation.account, services=service_registry.all()
        )
        prompt = f"{prompt}\n\n{instruction}"
    return bot.id, f"{prompt}\n\n{INTERNAL_MESSAGES_PROMPT}", get_agent_tools(conversation)


def get_agent_tools(conversation: Conversation) -> AllowedTools:
    """The tools that the key of the conversation's agent allows."""
    account_type = conversation.account.kind
    bot = _get_bot(conversation)
    tools = Toolkit.ALL
    if account_type == AccountKind.BOT:
        tools = tuple(get_tool_name(name, [bot.app], {bot.app}) for name in bot.user_tools)
    if account_type == AccountKind.BOT_ADMIN:
        admin_tools = (get_tool_name(name, [bot.app], {bot.app}) for name in bot.admin_tools)
        tools = (*admin_tools, *ADMIN_TOOLS)
    is_shared_thread = bool(conversation.thread_id) and conversation.channel.has_readable_threads
    if is_shared_thread and account_type in (AccountKind.BOT, AccountKind.BOT_ADMIN):
        tools = (*tools, *THREAD_TOOLS)
    return tools


def _get_bot(conversation: Conversation) -> Bot:
    # A web conversation belongs to Chat.
    app = "chat"
    if conversation.connection:
        app = conversation.connection.identity.get("app", app)
    return get_app(app).bot


async def release_sandbox(session: AsyncSession, account_id: str, *, scoped_to: str) -> None:
    """Release the account's sandbox in this scope, when it has one."""
    async with lock(f"chat:account:{account_id}"):
        identity = await SandboxIdentity.lookup(
            session, account_id=account_id, run_id=None, scoped_to=scoped_to
        )
        if identity:
            await sandbox_client.release(host_id=identity.host_id)


async def get_sandbox(
    session: AsyncSession,
    account_id: str,
    *,
    scoped_to: str,
    config: AgentConfig,
    allowed_tools: AllowedTools,
    secret_refs: list[SecretRef],
) -> tuple[Host, SandboxIdentity]:
    """The account's sandbox in this scope for a new turn: a live sandbox that holds
    the agent's current secrets, or a new one."""
    server = get_druks_mcp_server(allowed_tools=())
    token = await get_druks_account_token(
        session, account_id, allowed_tools, name=CHAT_KEY_NAME, scoped_to=scoped_to
    )
    refs = [
        *config.secret_refs,
        *secret_refs,
        SecretRef(
            name=get_bearer_token_env_var(server.name).lower(),
            secret_id=token.id,
            host=urlsplit(server.url).hostname,
        ),
    ]
    await session.commit()
    async with lock(f"chat:account:{account_id}"):
        identity = await SandboxIdentity.lookup(
            session,
            account_id=account_id,
            run_id=None,
            scoped_to=scoped_to,
            secret_refs=refs,
            secrets_hash=config.secrets_hash,
        )
        if identity:
            with suppress(ChatSandboxGone):
                return await attach_sandbox(session, identity), identity
        # One sandbox per account and scope: a sandbox with other secrets gives way to
        # the new one.
        if previous_identity := await SandboxIdentity.lookup(
            session, account_id=account_id, run_id=None, scoped_to=scoped_to
        ):
            await sandbox_client.release(host_id=previous_identity.host_id)
        template = await get_template_id(Bridge.sandbox)
        identity, entries = await SandboxIdentity.create(
            session,
            account_id=account_id,
            run_id=None,
            scoped_to=scoped_to,
            secret_refs=refs,
            secrets_hash=config.secrets_hash,
        )
        host = await sandbox_client.provision(
            machine=Bridge.sandbox.get_machine(),
            idempotency_key=f"chat:{account_id}:{identity.id}",
            secrets={**config.secrets, **entries},
            template=template,
            identity=identity,
            env=config.env or None,
        )
        await Bridge(host).start()
        return host, identity


async def get_running_sandbox(session: AsyncSession, account_id: str, *, scoped_to: str) -> Host:
    """The account's live sandbox in this scope, whatever its secrets: the sandbox a sent
    turn runs in."""
    identity = await SandboxIdentity.lookup(
        session, account_id=account_id, run_id=None, scoped_to=scoped_to
    )
    if identity:
        return await attach_sandbox(session, identity)
    raise ChatSandboxGone("The account has no live Chat sandbox.")


async def attach_sandbox(session: AsyncSession, identity: SandboxIdentity) -> Host:
    await session.commit()
    try:
        async with sandbox_client.attach(host_id=identity.host_id) as host:
            await Bridge(host).start()
        return host
    except HostGone as error:
        await identity.revoke()
        raise ChatSandboxGone("The account's Chat sandbox is gone.") from error


async def reset_live_stream(conversation_id: str) -> None:
    """Drop the live events; open pages reload the saved messages."""
    await get_client().delete(events_key(conversation_id))
    await publish(conversation_id, {"type": "messages"})


@DBOS.workflow(name="chat.deliver")
async def deliver(conversation_id: str) -> None:
    # Before the lock, so a message behind a running turn is acknowledged at once.
    has_new_message = await DBOS.run_step_async(
        StepOptions(name="chat.deliver.acknowledge", retries_allowed=True, max_attempts=5),
        acknowledge_messages,
        conversation_id,
    )
    # Only a new message of the person starts the wait for a review again: before the turns,
    # so that a wait that an earlier delivery began does not end during a short turn, and
    # after them, so that it counts from the agent's answer.
    if has_new_message:
        await DBOS.run_step_async(
            StepOptions(name="chat.deliver.lesson_review", retries_allowed=True, max_attempts=5),
            queue_review,
            conversation_id,
        )
    # The lock covers the retries and the failure. Another delivery cannot take the
    # messages between them.
    async with lock(f"chat:{conversation_id}:delivery"):
        try:
            await DBOS.run_step_async(
                StepOptions(
                    name="chat.deliver.turns",
                    retries_allowed=True,
                    max_attempts=5,
                    should_retry=lambda error: getattr(error, "is_retryable", True),
                ),
                deliver_turns,
                conversation_id,
            )
        except ChatAgentRefusedError as error:
            await record_failed(conversation_id, str(error))
        except ChatHarnessNotConnectedError as error:
            error_message = str(error)
            if endpoint := get_settings().urls.endpoint.rstrip("/"):
                error_message += f" Open {endpoint}/settings/providers"
            await record_failed(conversation_id, error_message)
        except ChatHarnessError as error:
            await record_failed(conversation_id, f"{error} Send the message again to retry.")
        except Exception:
            logger.exception("Chat delivery failed for conversation %s", conversation_id)
            await record_failed(conversation_id, DELIVERY_FAILED_MESSAGE)
    if has_new_message:
        await DBOS.run_step_async(
            StepOptions(
                name="chat.deliver.lesson_review_after_turns", retries_allowed=True, max_attempts=5
            ),
            queue_review,
            conversation_id,
        )


async def queue_review(conversation_id: str) -> None:
    """Queue a review of the conversation for a lesson of its agent, when one is due. It
    runs once the conversation stays quiet for ``LESSON_REVIEW_QUIET_SECONDS``, and at the latest
    ``LESSON_REVIEW_WAIT_LIMIT_SECONDS`` after the wait began. Each call starts the quiet time
    again, and the review reads up to the newest message of the last call. DBOS keeps the
    wait in Postgres, so the wait survives a restart."""
    async with step_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        if conversation.has_lesson_reviews and (
            until_message_id := await conversation.get_review_until(session)
        ):
            options: EnqueueOptions = {
                "workflow_name": LESSON_REVIEW_WORKFLOW,
                "queue_name": TASK_QUEUE,
            }
            reviews = DebouncerClient(
                get_dbos_client(), options, debounce_timeout_sec=LESSON_REVIEW_WAIT_LIMIT_SECONDS
            )
            await reviews.debounce_async(
                conversation_id, LESSON_REVIEW_QUIET_SECONDS, conversation_id, until_message_id
            )


async def acknowledge_messages(conversation_id: str) -> bool:
    """Acknowledge the pending messages. Returns whether the person wrote a new message."""
    async with step_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        messages = await acknowledge_pending(session, conversation)
        return any(not message.is_internal for message in messages)


async def deliver_turns(conversation_id: str) -> None:
    async with step_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        await deliver_pending(session, conversation)


async def end_turns(conversation_id: str, error_message: str) -> None:
    """Give the pending messages the failed state; a delivered turn runs on. On a
    live channel, also save a reply that says so and queue its send."""
    async with step_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        messages = await conversation.end_pending_messages(session, MessageState.FAILED)
        person_messages = [message for message in messages if not message.is_internal]
        if person_messages and conversation.connection and not await conversation.is_held(session):
            newest_message = max(
                person_messages, key=lambda message: (message.created_at, message.id)
            )
            # Only an operator can change a setting or credential.
            if conversation.account.kind == AccountKind.OPERATOR:
                message = error_message
            else:
                message = DELIVERY_FAILED_MESSAGE
            reply = await conversation.create_message(
                session,
                body=message,
                role=MessageRole.ASSISTANT,
                reply_to=newest_message,
            )
            await queue_reply(session, reply)


async def send_reply(conversation_id: str, reply_id: str) -> None:
    async with step_session() as session:
        conversation = await session.get(Conversation, conversation_id)
        if not conversation.is_active:
            logger.info(
                "Druks does not send reply %s to deleted conversation %s.",
                reply_id,
                conversation_id,
            )
            return
        # A person who took the chat over after the turn ended answers it instead.
        if await conversation.is_held(session):
            logger.info(
                "Druks does not send reply %s to held conversation %s.", reply_id, conversation_id
            )
            return
        reply = await session.get(Message, reply_id)
        await conversation.channel.send_reply(session, conversation, reply)


@DBOS.workflow(name=DELIVER_REPLY_WORKFLOW)
async def deliver_reply(conversation_id: str, reply_id: str) -> None:
    await DBOS.run_step_async(
        StepOptions(name="chat.deliver.reply", retries_allowed=True, max_attempts=5),
        send_reply,
        conversation_id,
        reply_id,
    )


async def queue_reply(session: AsyncSession, reply: Message) -> None:
    """Queue the send of a saved reply to its channel, in the session's transaction. The
    turn commits the reply and its send together, so a refused send runs again on its own
    and the turn does not run again."""
    options: EnqueueOptions = {
        "workflow_name": DELIVER_REPLY_WORKFLOW,
        "queue_name": NOTIFICATIONS_QUEUE,
        "workflow_id": f"{DELIVER_REPLY_WORKFLOW}:{reply.id}",
    }
    await enqueue_in_transaction(session, options, reply.conversation_id, reply.id)


async def record_failed(conversation_id: str, error_message: str) -> None:
    await DBOS.run_step_async(
        StepOptions(name="chat.deliver.failed"), end_turns, conversation_id, error_message
    )
    await reset_live_stream(conversation_id)
    await publish(conversation_id, {"type": "error", "detail": error_message})


async def acknowledge_pending(session: AsyncSession, conversation: Conversation) -> list[Message]:
    """Acknowledge each pending channel message, and return the pending messages. A failure
    only logs."""
    messages = await conversation.list_pending_messages(session)
    channel_messages = [message for message in messages if message.source_id]
    if channel_messages and not await conversation.is_held(session):
        for message in channel_messages:
            try:
                await conversation.channel.acknowledge(session, conversation, message)
            except Exception as error:
                logger.warning("Chat could not acknowledge message %s: %s", message.id, error)
    return messages


def get_command_arguments(text: str, parameters: dict) -> dict:
    """The values after the name of a command, as the required arguments of its tool."""
    try:
        _, *values = shlex.split(text)
        arguments = dict(zip(parameters["required"], values, strict=True))
    except ValueError as error:
        raise ToolCallRefused("Give one value for each input.") from error
    for name, value in arguments.items():
        if parameters["properties"][name].get("type", "string") != "string":
            # The tool refuses a value of the wrong type and says why.
            with suppress(ValueError):
                arguments[name] = json.loads(value)
    return arguments


async def deliver_start(
    session: AsyncSession, conversation: Conversation, message: Message
) -> None:
    """Start what the person's message names with ``!``, or what it confirms."""
    text = message.body.strip()
    if text.startswith("!"):
        await deliver_command(session, conversation, message)
    elif text.casefold().removesuffix(".") in CONFIRMATIONS:
        await deliver_confirmation(session, conversation, message)


async def deliver_command(
    session: AsyncSession, conversation: Conversation, message: Message
) -> None:
    """Run the tool that the message names, and answer the person with no turn of the agent.
    A name that Druks does not know stays for the agent."""
    text = message.body.strip()
    word = text.split(maxsplit=1)[0]
    allowed_tools = get_agent_tools(conversation)
    command = await get_chat_command(word[1:], conversation.account, allowed_tools)
    if not command:
        return
    await close_questions(session, conversation.id)
    tool, parameters = command
    answer = UNKNOWN_START_MESSAGE
    if await claim_start(message):
        try:
            result = await run_tool(
                session,
                conversation,
                tool,
                get_command_arguments(text, parameters),
                allowed_tools=allowed_tools,
                key_name=CHAT_KEY_NAME,
            )
        except ToolCallRefused as error:
            usage = " ".join([word, *(f"<{name}>" for name in parameters["required"])])
            answer = f"{error}\n\n`{usage}`"
        else:
            await save_start_results(
                session, conversation, message, [f"{tool} returned {to_json(result).decode()}."]
            )
            # The start of a workflow of a file answers with a WorkflowStart. A tool of a
            # Python app answers with the id of the run alone.
            try:
                run_id = WorkflowStart.model_validate(result).id
            except pydantic.ValidationError:
                run_id = str(result)
            if run := await session.get(Run, run_id):
                label = run.workflow.get_label()
                # A tool can answer with a run that was active before the command.
                if run.created_at < message.created_at:
                    answer = (
                        f"{label} was active already. Druks started nothing new and did not "
                        "use the values of this command."
                    )
                else:
                    answer = f"{label} started."
                if link := run.get_link():
                    answer += f" [Open the run]({link})"
            else:
                answer = f"`{word}` is done."
    message.state = MessageState.REPLIED
    reply = await conversation.create_message(
        session, answer, role=MessageRole.ASSISTANT, reply_to=message
    )
    await session.commit()
    await send_assistant_message(session, conversation, reply)


async def deliver_confirmation(
    session: AsyncSession, conversation: Conversation, message: Message
) -> None:
    """Start what the reply before the message asks about. The agent reads the results in the
    turn of the message."""
    starts = await message.get_unconfirmed_starts(session)
    if not starts:
        return
    await close_questions(session, conversation.id)
    results = []
    if await claim_start(message):
        for start in starts:
            try:
                result = await run_tool(
                    session,
                    conversation,
                    start["tool"],
                    start["arguments"],
                    allowed_tools=get_agent_tools(conversation),
                    key_name=CHAT_KEY_NAME,
                )
            except ToolCallRefused as error:
                results.append(f"{start['tool']} refused: {error}")
            else:
                results.append(f"{start['tool']} returned {to_json(result).decode()}.")
    elif not any(
        pending.reply_to == message.id
        for pending in await conversation.list_pending_messages(session)
    ):
        results = [f"{start['tool']}: {UNKNOWN_START_MESSAGE}" for start in starts]
    if results:
        await save_start_results(session, conversation, message, results)
    await session.commit()


async def deliver_lesson_answer(
    session: AsyncSession, conversation: Conversation, message: Message
) -> None:
    """Decide the lesson that the newest question since the person's message before this
    one asks about, when the message picks a choice of the question by its label or its
    number. A reply of the agent that asks nothing can come between the question and the
    answer. Only the person's next message answers the question. Druks answers the person,
    and no turn of the agent runs. The person whose correction proposed the lesson decides
    it: the question that its state chose gives the labels, and only the agent's owner at the
    answer accepts or declines.
    A notice to the agent's owner and a flagged proposal ask nothing, so an answer to them
    stays for the agent. An answer to a lesson that was decided on the agent's page after
    Druks asked gets a reply that says so."""
    lessons = await message.list_asked_lessons(session, conversation.account_id)
    if not lessons:
        return
    lesson = lessons[0]
    is_first = False
    if ask := get_lesson_question(lesson):
        if not (choice := message.get_choice(ask)):
            return
        is_first = choice == ask["choices"][0]
    elif lesson.state in (LessonState.UNSENT, LessonState.PROPOSED) or not (
        message.answers_lesson_question(lessons)
    ):
        return
    await close_questions(session, conversation.id)
    try:
        if not ask:
            body = LESSON_DECIDED_MESSAGE.format(state=lesson.state)
        elif lesson.state == LessonState.UNSENT and is_first:
            await lesson.send(session)
            body = LESSON_SENT_MESSAGE
            if lesson.state == LessonState.WITHDRAWN:
                body = LESSON_OWNER_HAS_IT_MESSAGE
        elif lesson.state == LessonState.UNSENT:
            await lesson.withdraw(session)
            body = LESSON_WITHDRAWN_MESSAGE
        elif conversation.agent.owner_id != conversation.account_id:
            # The person owned the agent when Druks asked. Only the owner decides now.
            body = LESSON_OWNER_DECIDES_MESSAGE
        elif is_first:
            await lesson.accept(session, decided_by=conversation.account)
            body = LESSON_ACCEPTED_MESSAGE
        else:
            await lesson.decline(session, decided_by=conversation.account)
            body = LESSON_DECLINED_MESSAGE
    except ValidationError as error:
        # The lesson waits, so the person's next message can still answer the question.
        body, lesson_id = str(error), lesson.id
    else:
        lesson_id = None
    message.state = MessageState.REPLIED
    answered = await conversation.create_message(
        session, body, role=MessageRole.ASSISTANT, reply_to=message, lesson_id=lesson_id
    )
    await session.commit()
    await send_assistant_message(session, conversation, answered)


async def show_lesson_notices(session: AsyncSession, conversation: Conversation) -> None:
    """Show the agent's owner, in their direct conversation with the agent, each proposal
    from another person that waits for them and that no conversation of the owner showed
    yet. A conversation in a shared room shows none, so the notices wait for a direct one.
    The notice shows the exact rule, the rules that it replaces and what a flagged
    proposal's conversation read, and links to the proposal on the agent's page, where the
    owner decides."""
    agent = conversation.agent
    if agent and agent.owner_id == conversation.account_id and not conversation.thread_id:
        for lesson in await agent.list_unnoticed_proposals(session):
            if await claim_lesson_notice(lesson):
                body = await get_lesson_text(session, LESSON_NOTICE_MESSAGE, lesson)
                body += LESSON_ON_PAGE_MESSAGE + get_lesson_link(lesson)
                notice = await conversation.create_message(
                    session, body, role=MessageRole.ASSISTANT, lesson_id=lesson.id
                )
                await session.commit()
                await send_assistant_message(session, conversation, notice)


async def claim_lesson_notice(lesson: Lesson) -> bool:
    """Whether this delivery is the first one to show the notice of the lesson."""
    return bool(
        await get_client().set(
            LESSON_NOTICE_CLAIM_KEY.format(lesson=lesson.id),
            "1",
            nx=True,
            ex=LESSON_NOTICE_CLAIM_SECONDS,
        )
    )


async def claim_start(message: Message) -> bool:
    """Whether this delivery is the first one to start something for the message. A delivery
    can stop after a start and before it saves the result. It then runs again."""
    return bool(
        await get_client().set(
            START_CLAIM_KEY.format(message=message.id), "1", nx=True, ex=START_CLAIM_SECONDS
        )
    )


async def save_start_results(
    session: AsyncSession, conversation: Conversation, message: Message, results: list[str]
) -> None:
    """Keep the results of what the message started, for the agent's next turn."""
    await conversation.create_message(
        session,
        START_RESULTS_MESSAGE.format(results="\n".join(results)),
        reply_to=message,
        is_internal=True,
        state=MessageState.DEFERRED,
    )


async def deliver_pending(session: AsyncSession, conversation: Conversation) -> None:
    await session.commit()
    while message := await conversation.get_unanswered_message(session):
        # Delivery reuses its session across turns, and a person can delete the chat meanwhile.
        await session.refresh(conversation, ["deleted_at"])
        if not conversation.is_active:
            logger.info("Druks stops delivery to deleted conversation %s.", conversation.id)
            return
        if message.state == MessageState.PENDING:
            if await conversation.is_held(session):
                return
            await reset_live_stream(conversation.id)
            # A bot serves outside people, so only the operator reaches the enabled MCP
            # servers and holds their own sign-ins.
            mcp_servers, secret_refs, connections, sign_ins = (), [], [], []
            # A saved agent reaches only the services that it lists. The Bot reaches all.
            services = None
            lessons = []
            if conversation.agent:
                # One delivery sends several turns, and each turn reads the agent again.
                await session.refresh(conversation.agent)
                services = conversation.agent.services
                # The agent can change owner or turn private after the conversation began.
                if not conversation.agent.is_visible_to(conversation.account):
                    owner = await session.get(Account, conversation.agent.owner_id)
                    reason = PRIVATE_AGENT_MESSAGE.format(owner=owner.username)
                    raise ChatAgentRefusedError(f"The agent cannot answer: {reason}")
                lessons = await conversation.agent.list_lessons(session)
            if conversation.account.kind == AccountKind.OPERATOR:
                if not message.is_internal:
                    await deliver_lesson_answer(session, conversation, message)
                    if message.state == MessageState.PENDING:
                        await deliver_start(session, conversation, message)
                    if message.state == MessageState.REPLIED:
                        continue
                    await show_lesson_notices(session, conversation)
                # A server the operator has not connected must not stop the chat.
                mcp_servers, secret_refs = await Workspace.get_all_mcp_servers(
                    session,
                    subject=None,
                    account_id=conversation.account_id,
                    skip_unauthenticated=True,
                    services=services,
                )
                connections = await list_connections(session, conversation.account, services)
                secret_refs.extend(
                    [
                        SecretRef(
                            name=connection.service.slug,
                            secret_id=connection.id,
                            host=await connection.service.get_host(),
                        )
                        for connection in connections
                    ]
                )
                sign_ins = await list_sign_ins(session, conversation.account, services)
            bot_id, prompt, tools = await get_agent(
                session, conversation, sign_ins=sign_ins, lessons=lessons
            )
            try:
                if conversation.agent:
                    config = await conversation.agent.get_config(session)
                    # A saved agent reads its credential without the conversation's account.
                    await check_billing(
                        session, conversation.account_id, config.model, config.billing
                    )
                else:
                    subscription_provider = None
                    if bot_id == get_app("chat").bot.id:
                        subscription_provider = conversation.account.chat_subscription
                    config = await get_config(
                        session,
                        bot_id,
                        conversation.account_id,
                        subscription_provider=subscription_provider,
                    )
            except AgentConfigError as error:
                raise ChatHarnessError(f"The agent cannot run: {error}") from error
            except HarnessNotConnectedError as error:
                raise ChatHarnessNotConnectedError(f"The agent cannot run: {error}") from error
            if not config.harness_class.adapter_command:
                adapters = ", ".join(
                    harness.name for harness in get_harnesses() if harness.adapter_command
                )
                raise ChatHarnessError(
                    f"Chat runs on {adapters}. The Bot's settings select "
                    f"{config.harness_class.name}. Set its harness to one of them."
                )
            host, identity = await get_sandbox(
                session,
                conversation.account_id,
                scoped_to=conversation.scoped_to,
                config=config,
                allowed_tools=tools,
                secret_refs=secret_refs,
            )
            naming = None
            try:
                for connection in connections:
                    await connection.service.prepare_sandbox(host, connection)
                bridge = Bridge(host)
                turn = await send_turn(
                    session,
                    conversation,
                    message,
                    bridge=bridge,
                    identity=identity,
                    config=config,
                    prompt=prompt,
                    mcp_servers=mcp_servers,
                    lesson_ids=[lesson.id for lesson in lessons],
                )
                if turn:
                    if not conversation.connection and not conversation.title:
                        naming_prompt = NAMING_PROMPT.format(message=message.body[:2000])
                        naming = asyncio.create_task(
                            host.exec(
                                [*config.harness_class.reply_command, naming_prompt], timeout=30
                            )
                        )
                    await follow_turn(session, conversation, turn, bridge, naming=naming)
            finally:
                if naming:
                    naming.cancel()
                await host.aclose()
            continue
        try:
            host = await get_running_sandbox(
                session, conversation.account_id, scoped_to=conversation.scoped_to
            )
        except ChatSandboxGone:
            await _interrupt_turn(session, conversation)
            # The worker died while it followed the turn, so the channel still shows that
            # the agent works.
            if channel := conversation.channel:
                await channel.show_working(session, conversation, message, is_working=False)
            continue
        try:
            await follow_turn(session, conversation, message, Bridge(host))
        finally:
            await host.aclose()


async def send_turn(
    session: AsyncSession,
    conversation: Conversation,
    message: Message,
    *,
    bridge: Bridge,
    identity: SandboxIdentity,
    config: AgentConfig,
    prompt: str,
    mcp_servers: tuple[McpServer, ...],
    lesson_ids: Sequence[str],
) -> Message | None:
    """Start the agent, transcribe the pending voice notes, and send the pending
    messages, with the deferred messages that wait for them. The turn's message records
    ``lesson_ids``, the lessons in ``prompt``. Return the turn's message, unless a Stop or
    pause came first."""
    host = bridge.host
    status = await bridge.request("status", conversationId=conversation.id)
    if status["status"] == "running":
        raise ChatBridgeError("The bridge has a turn that Druks did not expect.")
    sandbox_home = get_remote_home(host.ssh_username)
    conversation_root = f"{get_work_root(host.ssh_username)}/chat/{conversation.id}"
    archive_path = ""
    if not status["sessionId"] and conversation.session_file:
        archive_path = f"{conversation_root}/restore.tar.gz"
        await host.upload_file(
            local=get_file_storage().path(conversation.session_file.id),
            remote=archive_path,
        )
    skills: list[str] = []
    if conversation.agent and config.harness_class.skills_folder:
        skills = await conversation.agent.list_enabled_skills(session)
        folder = f"{sandbox_home}/{config.harness_class.skills_folder}"
        # The box keeps the names Druks put in it. A skill removed from Druks has no row
        # left, so only this record says it must leave the box. Nothing else in the
        # folder is touched.
        record = f"{folder}.delivered"
        delivered_skills = {
            name for name in (await host.exec(["cat", record])).stdout.splitlines() if name
        }
        if dropped_skills := delivered_skills - set(skills):
            await host.exec(["rm", "-rf", *(f"{folder}/{name}" for name in sorted(dropped_skills))])
        if skills:
            await host.upload_dir(local=get_settings().skills_dir, remote=folder, members=skills)
        if delivered_skills != set(skills):
            await host.exec(["sh", "-c", 'printf "%s\\n" "$@" > "$0"', record, *skills])
    server = get_druks_mcp_server(allowed_tools=())
    account_type = conversation.account.kind
    timeout = 0 if account_type == AccountKind.OPERATOR else config.timeout
    session_servers = [
        {
            "name": mcp_server.name,
            "url": mcp_server.url,
            "headers": mcp_server.get_request_headers(),
        }
        for mcp_server in mcp_servers
    ]
    acp_servers = [
        {
            "name": server.name,
            "url": server.url,
            "headers": {
                # The box holds the placeholder of Druks' token as the whole header.
                "Authorization": f"${{{get_bearer_token_env_var(server.name)}}}",
                # Each tool call names its conversation, so a run that it starts reports back.
                CONVERSATION_HEADER: conversation.id,
            },
        },
        *session_servers,
    ]
    # The bridge reopens a live session when its instructions, MCP servers or skills change.
    setup_values = [prompt, server.url, session_servers]
    if conversation.agent:
        setup_values.append(skills)
    setup = hashlib.sha256(to_json(setup_values)).hexdigest()
    await bridge.request(
        "start",
        conversationId=conversation.id,
        archivePath=archive_path,
        setup=setup,
        harness=config.harness_class.name,
        command=config.harness_class.adapter_command,
        efforts=list_efforts_down_from(config.effort),
        fastMode=config.fast_mode,
        **config.harness_class.get_acp_session(
            account_type,
            config.model,
            prompt,
            config.identity,
            sandbox_home,
            conversation_root,
            mcp_servers=acp_servers,
            include_apps=config.include_apps,
        ),
    )
    expires_at = Base.utc_now() + timedelta(seconds=SANDBOX_HOST_LEASE_SECONDS)
    await sandbox_client.set_expiry(host_id=host.id, expires_at=expires_at)
    identity.expires_at = expires_at
    # The account's other conversations write this row too. Release it before the
    # transcription calls.
    await session.commit()
    # The sandbox can take seconds to start, and a person can take the chat over meanwhile.
    if conversation.connection and await conversation.is_held(session):
        return
    messages = []
    # A web turn takes one message of the person. A channel's turn takes all that wait, up to
    # the next command, which Druks answers itself.
    is_collecting = bool(conversation.connection)
    for pending in await conversation.list_pending_messages(session):
        if pending.state == MessageState.DEFERRED or pending.id == message.id:
            messages.append(pending)
        elif is_collecting:
            if (
                account_type == AccountKind.OPERATOR
                and not pending.is_internal
                and pending.body.lstrip().startswith("!")
            ):
                is_collecting = False
            else:
                messages.append(pending)
    notes = []
    for pending in messages:
        file = pending.file
        if file and file.content_type.startswith("audio/"):
            try:
                pending.transcript = await get_transcript(session, file)
            except (TranscriptionError, ServiceNotConnectedError) as error:
                logger.warning("Chat message %s has no transcript: %s", pending.id, error)
                notes.append(
                    await conversation.create_message(
                        session, TRANSCRIPTION_FAILED_MESSAGE, is_internal=True
                    )
                )
    # The notes are the newest messages, so they close the turn.
    turn_messages = [*messages, *notes]
    delivered_messages = [
        pending
        for pending in turn_messages
        if pending.state == MessageState.PENDING and await pending.mark_delivered(session)
    ]
    if delivered_messages:
        delivered_messages += [
            pending
            for pending in turn_messages
            if pending.state == MessageState.DEFERRED and await pending.mark_delivered(session)
        ]
        delivered_messages.sort(key=attrgetter("created_at", "id"))
        turn = delivered_messages[-1]
        turn.model = config.model
        turn.subscription_id = config.subscription.id if config.subscription else None
        turn.lessons = list(lesson_ids)
    # What the person writes answers the agent's open questions, so their buttons go.
    if any(not delivered_message.is_internal for delivered_message in delivered_messages):
        await close_questions(session, conversation.id)
    await session.commit()
    if delivered_messages:
        await bridge.request(
            "prompt",
            conversationId=conversation.id,
            messageId=turn.id,
            content=await get_turn_content(
                host, conversation, conversation_root, delivered_messages
            ),
            timeout=timeout,
        )
        await publish(conversation.id, {"type": "messages"})
        return turn
    return


async def get_transcript(session: AsyncSession, file: File) -> str:
    """The words in a voice note, from the Speech To Text card. Druks refuses a note
    over the upload cap before the call."""
    if file.size > MAX_UPLOAD_BYTES:
        raise TranscriptionError(
            f"The voice note is {file.size} bytes. The cap is {MAX_UPLOAD_BYTES} bytes."
        )
    content = get_file_storage().open(file.id)
    return await SpeechToText.transcribe(
        session, name=file.name, content_type=file.content_type, content=content
    )


async def upload_file(
    session: AsyncSession, conversation: Conversation, file_id: str, name: str, content: bytes
) -> str:
    """Put a thread file in the conversation's folder in the agent's sandbox, beside the
    files its messages carry. The path the agent opens."""
    host = await get_running_sandbox(
        session, conversation.account_id, scoped_to=conversation.scoped_to
    )
    try:
        conversation_root = f"{get_work_root(host.ssh_username)}/chat/{conversation.id}"
        # The poster names the file. Only the base name joins the sandbox path.
        remote_path = f"{conversation_root}/files/{file_id}/{PurePosixPath(name).name}"
        with tempfile.NamedTemporaryFile() as staged_file:
            await asyncio.to_thread(Path(staged_file.name).write_bytes, content)
            await host.upload_file(local=Path(staged_file.name), remote=remote_path)
    finally:
        await host.aclose()
    return remote_path


async def get_turn_content(
    host: Host, conversation: Conversation, conversation_root: str, messages: list[Message]
) -> list[dict]:
    """The ACP content blocks the agent reads: the time in the timezone of the
    conversation's account, then each message's text, with
    the words of its voice note under a marker, then its file. A person's text and file
    sit between two markers with the turn's nonce. An image travels in the
    prompt. Audio adds nothing more. Any other file goes to the conversation's folder in
    the sandbox, and the agent gets a link to it."""
    now = Base.utc_now().astimezone(ZoneInfo(conversation.account.local_timezone))
    content = [
        {"type": "text", "text": TIME_MESSAGE.format(now=now.isoformat(), timezone=now.tzinfo)}
    ]
    nonce = secrets.token_hex(8)
    for message in messages:
        parts = [message.body]
        if message.transcript:
            parts += [VOICE_NOTE_MARKER, message.transcript]
        blocks = []
        if file := message.file:
            if file.content_type.startswith("image/") and file.size <= MAX_UPLOAD_BYTES:
                image = get_file_storage().open(file.id)
                blocks.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(image).decode(),
                        "mimeType": file.content_type,
                    }
                )
            elif not file.content_type.startswith("audio/"):
                # The sender names the file. Only the base name joins the sandbox path.
                name = PurePosixPath(file.name).name
                remote_path = f"{conversation_root}/files/{file.id}/{name}"
                await host.upload_file(local=get_file_storage().path(file.id), remote=remote_path)
                blocks.append(
                    {
                        "type": "resource_link",
                        "uri": PurePosixPath(remote_path).as_uri(),
                        "name": name,
                        "mimeType": file.content_type,
                    }
                )
        if not message.is_internal and (any(parts) or blocks):
            parts.insert(0, PERSON_BEGIN.format(nonce=nonce))
            end = PERSON_END.format(nonce=nonce)
            if blocks:
                blocks.append({"type": "text", "text": end})
            else:
                parts.append(end)
        if text := "\n".join(part for part in parts if part):
            content.append({"type": "text", "text": text})
        content += blocks
    return content


async def _interrupt_turn(
    session: AsyncSession, conversation: Conversation, *, error: str = "", harness: str = ""
) -> None:
    """End the turn as interrupted and, on a live channel that runs turns, tell the person it
    stopped before it finished — otherwise they wait for a reply that never comes. A usage or
    rate limit, and a refused key or sign-in, name themselves and point an operator at
    Providers, like the disconnected-provider reply; everyone else gets the plain line. The
    web chat shows its own Interrupted state, and the reply only when it names the cause."""
    messages = await conversation.end_turn(session, MessageState.INTERRUPTED)
    person_messages = [message for message in messages if not message.is_internal]
    if person_messages and not await conversation.is_held(session):
        newest_message = max(person_messages, key=lambda message: (message.created_at, message.id))
        # Only an operator can change a credential, so only they get the cause and its link.
        is_operator = conversation.account.kind == AccountKind.OPERATOR
        # A missing bridge state names no harness.
        harness_class = get_harness(harness)
        failure = harness_class and harness_class.classify_failure(error)
        cause = None
        # A usage limit and a rate limit are the two QUOTA failures.
        if is_operator and failure and failure.retry == Retry.QUOTA:
            cause = USAGE_LIMIT_INTERRUPTED_MESSAGE
        elif is_operator and failure is HarnessAuthError:
            cause = AUTH_INTERRUPTED_MESSAGE
        if cause and (endpoint := get_settings().urls.endpoint.rstrip("/")):
            cause += f" Open {endpoint}/settings/providers"
        if cause or conversation.connection:
            reply = await conversation.create_message(
                session,
                body=cause or INTERRUPTED_MESSAGE,
                role=MessageRole.ASSISTANT,
                reply_to=newest_message,
            )
            if conversation.connection:
                await queue_reply(session, reply)
    await session.commit()
    await reset_live_stream(conversation.id)


async def get_turn_usage(
    session: AsyncSession, status: dict
) -> tuple[float, dict[str, int] | None]:
    """The turn's cost in dollars and its tokens by kind. The cost is the growth of the
    session's reported cost, or else the price of the tokens that its session files gained.
    The tokens are those that the session files gained, or else those that the adapter
    reported for the prompt. None when the turn used no tokens."""
    cost = status["cost"] - status["costBefore"]
    if status["usage"]:
        harness = get_harness(status["harness"])
        prices = await ProviderCatalog.get_prices(session, harness.provider)
        file_cost, tokens = harness.get_token_usage(
            status["usage"], before=status["usageBefore"], prices=prices
        )
        return cost or file_cost, tokens
    # A bridge of an older Druks reports no usage for the prompt.
    return cost, normalize_token_usage({"provider": "acp", **status.get("promptUsage", {})})


async def follow_turn(
    session: AsyncSession,
    conversation: Conversation,
    message: Message,
    bridge: Bridge,
    naming: asyncio.Task | None = None,
) -> None:
    """Stream the turn's events until the agent settles, then save the reply. A new web
    conversation gets its name as soon as the harness's naming call answers. The channel
    shows that the agent works until the turn ends, however it ends."""
    redis = get_client()
    position_key = f"chat:{conversation.id}:position"
    last_cost = None
    if channel := conversation.channel:
        await channel.show_working(session, conversation, message, is_working=True)
    try:
        while True:
            status = await bridge.request("status", conversationId=conversation.id)
            if status["messageId"] != message.id and status["status"] in BRIDGE_SETTLED_STATUSES:
                # The bridge never got the prompt: the turn's messages go back to pending, and the
                # delivery loop sends them again. The results of a start begin no turn of their
                # own, so they wait for the person's message.
                for pending in await conversation.end_turn(session, MessageState.PENDING):
                    # The next send can end on another message, which then runs the turn.
                    pending.model = pending.subscription_id = None
                    pending.lessons = []
                    if pending.is_internal and pending.reply_to:
                        pending.state = MessageState.DEFERRED
                await session.commit()
                return
            if status["status"] in ("missing", "interrupted"):
                if status["status"] == "interrupted" and status["messageId"] == message.id:
                    cost, tokens = await get_turn_usage(session, status)
                    message.save_turn_usage(
                        cost_usd=cost,
                        token_usage=tokens,
                        token_count=status.get("tokenCount", 0),
                        harness=status["harness"],
                    )
                # The bridge keeps the error of its last turn until the next one begins, so the
                # error counts only when it belongs to this turn's message.
                error = status.get("error", "") if status["messageId"] == message.id else ""
                await _interrupt_turn(session, conversation, error=error, harness=status["harness"])
                return
            if status["messageId"] != message.id:
                # The bridge moved on to a newer message, which runs its own turn; end this one.
                await conversation.end_turn(session, MessageState.INTERRUPTED)
                await session.commit()
                await reset_live_stream(conversation.id)
                return
            saved_position = await redis.get(position_key)
            position = json.loads(saved_position) if saved_position else {}
            after = position["sequence"] if position.get("epoch") == status["epoch"] else 0
            events = await bridge.events(conversation.id, after)
            if conversation.kind == ConversationKind.PREVIEW:
                cost, _ = await get_turn_usage(session, status)
                if cost != last_cost:
                    await publish(
                        conversation.id,
                        {"type": "cost", "messageId": message.id, "costUsd": cost},
                    )
                    last_cost = cost
            if events:
                position = {"epoch": status["epoch"], "sequence": events[-1]["sequence"]}
                async with redis.pipeline(transaction=True) as transaction:
                    for event in events:
                        transaction.xadd(
                            events_key(conversation.id),
                            {"event": json.dumps({"type": "event", **event})},
                        )
                    transaction.expire(events_key(conversation.id), SANDBOX_HOST_LEASE_SECONDS)
                    transaction.set(
                        position_key, json.dumps(position), ex=SANDBOX_HOST_LEASE_SECONDS
                    )
                    await transaction.execute()
                after = position["sequence"]
            if naming and naming.done():
                await name_conversation(session, conversation, naming)
                naming = None
            if status["status"] in ("replied", "cancelled") and after >= status["sequence"]:
                await finish_turn(session, conversation, message, bridge, status)
                if naming:
                    await name_conversation(session, conversation, naming)
                return
            if not events:
                await asyncio.sleep(0.25)
    finally:
        if channel:
            await channel.show_working(session, conversation, message, is_working=False)


async def finish_turn(
    session: AsyncSession,
    conversation: Conversation,
    message: Message,
    bridge: Bridge,
    status: dict,
) -> None:
    """Save the reply and the agent's session files, and send a channel's reply to its
    person. The blocks that the agent showed in the turn follow the reply's text, and the
    question that it asked follows both. When the person must confirm a start, Druks asks
    about the start in place of the agent's question. A web reply keeps the blocks, and the
    web chat shows the question's choices or its fields. A channel that
    draws blocks gets the text and the blocks in one message. A channel with buttons gets
    the question in that message too, with a button for each choice's label, and a channel
    with inputs gets a form's fields as inputs. Elsewhere the reply ends with the text form
    of the blocks, then the question and its numbered choices with their descriptions, or
    its numbered fields. The reply keeps the question on every channel, so Druks knows
    that the person's next message answers it."""
    body, tool_calls = await bridge.reply(conversation.id, message.id)
    cost, tokens = await get_turn_usage(session, status)
    message.save_turn_usage(
        cost_usd=cost,
        token_usage=tokens,
        token_count=status.get("tokenCount", 0),
        harness=status["harness"],
    )
    starts_key = unconfirmed_starts_key(conversation.id, message.id)
    conversation = await Conversation.get_locked(session, conversation.id)
    if not conversation.is_active:
        logger.info(
            "Druks drops the reply to message %s in deleted conversation %s.",
            message.id,
            conversation.id,
        )
        await conversation.end_turn(session, MessageState.CANCELLED)
        await session.commit()
        await get_client().delete(
            question_key(conversation.id, message.id),
            blocks_key(conversation.id, message.id),
            starts_key,
        )
        await reset_live_stream(conversation.id)
        return
    state = MessageState(status["status"])
    await conversation.end_turn(session, state)
    redis = get_client()
    saved_question = await redis.get(question_key(conversation.id, message.id))
    saved_blocks = await redis.get(blocks_key(conversation.id, message.id))
    ask, blocks = {}, None
    unconfirmed_entries = []
    # A turn that the person stopped asks nothing and shows nothing.
    if state == MessageState.REPLIED:
        unconfirmed_entries = [json.loads(entry) for entry in await redis.lrange(starts_key, 0, -1)]
        if unconfirmed_entries:
            limit = START_QUESTION_LIMIT // len(unconfirmed_entries)
            questions = []
            if len(unconfirmed_entries) > 1:
                questions.append(f"One answer is for all {len(unconfirmed_entries)} of these.")
            for entry in unconfirmed_entries:
                text = entry["question"]
                questions.append(text if len(text) <= limit else text[:limit] + "…")
            ask = {
                "question": "\n\n".join(questions),
                "choices": [{"label": label, "description": ""} for label in ("Start", "Not now")],
                "fields": [],
            }
        elif saved_question:
            # A question that the release before forms staged has no fields.
            ask = {"fields": [], **json.loads(saved_question)}
        if saved_blocks:
            blocks = json.loads(saved_blocks)
    channel = conversation.channel
    # The web chat and a channel that draws blocks keep them apart from the reply's text.
    is_stored = not channel or channel.has_blocks
    reply = await conversation.create_message(
        session,
        body,
        role=MessageRole.ASSISTANT,
        reply_to=message,
        tool_calls=tool_calls,
        harness=status["harness"],
        question=ask or None,
        blocks=blocks if is_stored else None,
    )
    if unconfirmed_entries:
        reply.unconfirmed_starts = [entry["start"] for entry in unconfirmed_entries]
        # A yes is for the newest question, so no older question keeps its buttons.
        await close_questions(session, conversation.id)
    if (
        state == MessageState.REPLIED
        and conversation.kind == ConversationKind.ONBOARDING
        and reply.task_services
    ):
        reply.shown_page = f"{TOOLS_CARD_PAGE}/{reply.id}"
    elif state == MessageState.REPLIED and conversation.has_cards and reply.browser_host:
        # The card asks the person for what the agent's last page needs, as the profile
        # stands now: a browser_sign_in after the page can have signed it out.
        profile = await BrowserProfile.lookup(
            session, account=conversation.account, host=reply.browser_host
        )
        if profile and profile.is_ready:
            has_card = not await BrowserPermission.exists(
                session, conversation_id=conversation.id, profile_id=profile.id
            )
        else:
            # A page of a site with no Ready profile opens with nobody signed in. The
            # person signs in only when the agent asks for it.
            has_card = bool(reply.get_tool_arguments(SIGN_IN_TOOL))
        if has_card:
            reply.shown_page = f"{BROWSER_CARD_PAGE}/{reply.id}"
    if blocks and not is_stored:
        if reply.answer:
            reply.body += "\n\n"
        reply.body += ui.Stack(blocks).to_markdown()
    text = ui.Stack(reply.answer_blocks).to_markdown()
    separator = "\n\n" if text else ""
    is_shown = bool(ask and channel and channel.shows_question(ask))
    if unconfirmed_entries and channel and not is_shown:
        reply.body += separator + ask["question"] + "\n\nReply yes to start."
    elif ask and channel and not is_shown:
        reply.body += separator + get_question_text(ask)
    if status["archivePath"]:
        session_file = File(path=status["archivePath"])
        await bridge.host.save_files(session, [session_file], app="chat")
        await conversation.set_session_file(session, session_file)
    # A person who took the chat over during the turn answers it instead.
    if (
        conversation.connection
        and state == MessageState.REPLIED
        and not await conversation.is_held(session)
    ):
        if is_shown:
            await queue_question(
                session,
                conversation,
                ask,
                text=text,
                blocks=reply.answer_blocks if reply.blocks else None,
            )
        elif reply.answer or reply.blocks:
            await queue_reply(session, reply)
        elif message.body == NO_ANSWER_MESSAGE:
            failure = await conversation.create_message(
                session, DELIVERY_FAILED_MESSAGE, role=MessageRole.ASSISTANT, reply_to=message
            )
            await queue_reply(session, failure)
        else:
            await conversation.create_message(session, NO_ANSWER_MESSAGE, is_internal=True)
    await session.commit()
    await redis.delete(
        question_key(conversation.id, message.id),
        blocks_key(conversation.id, message.id),
        starts_key,
    )
    await reset_live_stream(conversation.id)


async def start_workflow_conversation(workflow_id: str, agent_id: str) -> str:
    """Make the conversation of a run that no chat started, with the agent of its
    workflow, and return its id. Its first message gives the title of the workflow, what
    the run is about, and the page of the run. Where the channel of the account's
    notifications can reach the person, the conversation is a thread under that message
    there. Otherwise it is a web conversation.

    Call it in a step of the run. A start by an event is in the transaction of its
    delivery, and a message that Druks sent there stays when the delivery rolls back."""
    async with step_session() as session:
        run = await session.get(Run, workflow_id)
        # A retry keeps the conversation of the run that it retries.
        if run.conversation_id:
            return run.conversation_id
        conversation = await Conversation.create(
            session, account_id=run.account_id, agent_id=agent_id
        )
        conversation.kind = ConversationKind.WORKFLOW
        conversation.title = run.label
        body = ui.Card(title=run.label, description=run.subject_key or "").to_markdown()
        if link := run.get_link():
            body += f"\n\n[Open the run]({link})"
        # The message is the assistant's. ``Conversation.create`` saves a body as the person's.
        message = await conversation.create_message(session, body, role=MessageRole.ASSISTANT)
        channel = get_account_channel()
        if channel.service.is_enabled() and await channel.service.is_connected():
            await channel.start_workflow_thread(session, conversation, message)
        run.conversation_id = conversation.id
        return conversation.id


def get_question_text(ask: dict) -> str:
    """The question with its numbered choices and their descriptions, or its numbered
    fields, for a channel that shows neither as buttons or inputs. The person answers in
    their own words, with a choice's number or field by field."""
    questions = [
        " — ".join(part for part in (choice["label"], choice["description"]) if part)
        for choice in ask["choices"]
    ] or [
        field["label"]
        + "".join(f"\n    - {option['label']}" for option in field.get("options", []))
        for field in ask["fields"]
    ]
    return ask["question"] + "".join(
        f"\n{number}. {question}" for number, question in enumerate(questions, 1)
    )


async def queue_question(
    session: AsyncSession,
    conversation: Conversation,
    ask: dict,
    *,
    text: str,
    blocks: list[dict] | None = None,
) -> None:
    """Queue the post of a reply's ``text`` and ``blocks`` with the question after them, in
    the session's transaction. The channel shows a button for each choice's label, or an
    input for each field. A click answers as the person's message."""
    separator = "\n\n" if text else ""
    # The question starts where the reply ends, so a cut to fit takes only the reply.
    notification = await Notification.create(
        session,
        conversation_id=conversation.id,
        reason="question.asked",
        body=text + separator + ask["question"],
        blocks=blocks,
        question_offset=len(text),
        actions=[
            {"id": str(number), "label": choice["label"]}
            for number, choice in enumerate(ask["choices"], 1)
        ]
        or None,
        fields=ask["fields"] or None,
    )
    await queue_send(session, notification)


async def ask_about_lesson(
    session: AsyncSession, conversation: Conversation, lesson: Lesson
) -> None:
    """Show the proposed lesson in the conversation whose correction proposed it, with the
    rules that it replaces, and ask its person about it in a reply of the agent. The
    reply and its send are queued in the session's transaction, so a refused send runs
    again on its own. The agent's owner accepts or declines their own proposal. Another
    person sends their proposal to the owner or keeps it back. The question goes as the
    agent's questions go, so each channel draws it as a card or as numbered choices. The
    question closes the older questions of the conversation. The reply about a flagged
    proposal also tells what the conversation read. The owner's own flagged proposal asks
    nothing: the reply links to the proposal on the agent's page, where the owner
    decides."""
    text = await get_lesson_text(session, LESSON_PROPOSAL_MESSAGE, lesson)
    # An older question's button would otherwise answer this one.
    await close_questions(session, conversation.id)
    ask = get_lesson_question(lesson)
    channel = conversation.channel
    is_shown = bool(ask and channel and channel.shows_question(ask))
    body = text
    if not ask:
        body += LESSON_OUTSIDE_ON_PAGE_MESSAGE + get_lesson_link(lesson)
    elif channel and not is_shown:
        body += "\n\n" + get_question_text(ask)
    reply = await conversation.create_message(
        session,
        body,
        role=MessageRole.ASSISTANT,
        question=ask,
        lesson_id=lesson.id,
    )
    if is_shown:
        await queue_question(session, conversation, ask, text=text)
    elif channel and channel.has_turns:
        await queue_reply(session, reply)


async def get_lesson_text(session: AsyncSession, intro: str, lesson: Lesson) -> str:
    """``intro`` with the lesson's rule, then the rules that it replaces, and what the
    conversation of a flagged lesson read."""
    text = intro.format(rule=quote_rule(lesson.text))
    if lesson.replaces:
        replaced = await session.scalars(
            select(Lesson.text).where(Lesson.id.in_(lesson.replaces)).order_by(Lesson.created_at)
        )
        text += LESSON_REPLACES_MESSAGE.format(rules="\n\n".join(map(quote_rule, replaced)))
    if outside_read := lesson.outside_read:
        tool = LESSON_OUTSIDE_TOOL.format(tool=outside_read["tool"])
        if server := outside_read["server"]:
            tool += LESSON_OUTSIDE_SERVER.format(server=server)
        text += LESSON_OUTSIDE_MESSAGE.format(tool=tool)
    return text


def get_lesson_question(lesson: Lesson) -> dict | None:
    """What Druks asks the person whose correction proposed the lesson, by the lesson's
    state. The agent's owner accepts or declines their own proposal, and another person
    sends theirs to the owner. Nothing in a chat accepts or declines a flagged proposal."""
    if lesson.state == LessonState.UNSENT:
        return LESSON_SEND_FLAGGED_QUESTION if lesson.is_flagged else LESSON_SEND_QUESTION
    if lesson.state == LessonState.PROPOSED and not lesson.is_flagged:
        return LESSON_ACCEPT_QUESTION


def get_lesson_link(lesson: Lesson) -> str:
    """The link to the lesson on its agent's page, or nothing without an endpoint."""
    if endpoint := get_settings().urls.endpoint.rstrip("/"):
        return LESSON_PAGE_LINK.format(endpoint=endpoint, agent=lesson.agent_id, lesson=lesson.id)
    return ""


def quote_rule(rule: str) -> str:
    return "\n".join(f"> {line}" for line in rule.splitlines())


async def report_result(session: AsyncSession, run: Run, *, result) -> str | None:
    """Report a run's result to its chat, also when the run returned nothing. Returns
    the conversation to deliver, if any."""
    # Lazy import: the workflows of chat import this module.
    from .workflows import RunTask  # noqa: PLC0415

    # A person waits for a run that they started or retried. Nobody waits for a run that a
    # schedule started, so its task can end without a message in the chat.
    is_awaited = not run.schedule_id or run.retry_from
    if run.kind == RunTask.kind and not is_awaited and not result["has_report"]:
        logger.info("Druks does not report run %s: its task has nothing to report.", run.id)
        return
    body = await get_result_message(run, result=result)
    conversation = await session.get(Conversation, run.conversation_id)
    if conversation.is_active and conversation.is_web_workflow:
        # Chat has no unread mark, so nothing else tells the person of the result. It
        # goes out also when the agent no longer answers the person. Updates in the Inbox
        # finds the chat through the run.
        await notify_account(
            session,
            run.account_id,
            reason=RUN_FINISHED_REASON,
            body=f"{run.label} finished.",
            path=f"/chat/{conversation.id}",
            run_id=run.id,
        )
    return await report_run(session, run, body, outcome="finished")


async def get_result_message(run: Run, *, result) -> str:
    """The result text that Druks reports to the conversation of the run."""
    # ast-grep-ignore: rule-2 -- Zero and empty text are results; None means no result.
    if result is None and (key := run.subject_key):
        # The query can flush the run, and a flush expires subject_key's SQL expression.
        subject = await run.get_subject()
        body = NO_RESULT_ON_SUBJECT_MESSAGE.format(run=run.id, key=key, **subject)
    elif result is None:  # ast-grep-ignore: rule-2
        body = NO_RESULT_MESSAGE.format(run=run.id)
    else:
        body = RESULT_MESSAGE.format(run=run.id, result=to_json(result, fallback=str).decode())
    return body


async def report_failure(session: AsyncSession, run: Run, *, failure: str) -> str | None:
    """Report a run's failure to its chat, whether or not the run waited for an answer.
    Returns the conversation to deliver."""
    return await report_run(
        session,
        run,
        FAILURE_MESSAGE.format(run=run.id, failure=failure),
        outcome=f"failed: {failure}",
    )


@DBOS.workflow(name=POST_CANCEL_WORKFLOW)
async def post_cancel(run_id: str) -> None:
    """Post a cancelled run's report to its chat. `Run.cancel` queues it by name."""
    conversation_id = await DBOS.run_step_async(
        StepOptions(name="chat.post_cancel.report", retries_allowed=True, max_attempts=5),
        report_cancel,
        run_id,
    )
    if conversation_id:
        await DBOS.start_workflow_async(deliver, conversation_id)


async def report_cancel(run_id: str) -> str | None:
    """Report a run's cancel and its reason to its chat. Returns the conversation to
    deliver."""
    async with step_session() as session:
        run = await session.get(Run, run_id)
        reason = run.failure or "none given"
        return await report_run(
            session,
            run,
            CANCELLED_MESSAGE.format(run=run.id, reason=reason),
            outcome=f"was cancelled. The reason: {reason}",
        )


async def report_quota_wait(session: AsyncSession, run: Run, *, resumes_at: datetime) -> None:
    """Tell the person in the run's chat that the run waits for the usage limit, and when
    it continues, in the installation's timezone. No agent turn runs."""
    conversation = await session.get(Conversation, run.conversation_id)
    if not conversation.is_active:
        logger.info(
            "Druks does not report run %s to deleted conversation %s.", run.id, conversation.id
        )
        return
    local_time = resumes_at.astimezone(ZoneInfo(get_settings().timezone))
    notice = await conversation.create_message(
        session,
        QUOTA_WAIT_MESSAGE.format(resumes_at=local_time),
        role=MessageRole.ASSISTANT,
    )
    await session.commit()
    await send_assistant_message(session, conversation, notice)


async def report_quota_resume(session: AsyncSession, run: Run) -> str | None:
    """Tell the chat of a run that it continues after its usage-limit wait. Returns the
    conversation to deliver."""
    return await report_run(
        session,
        run,
        QUOTA_RESUMED_MESSAGE.format(run=run.id),
        outcome="continues after its usage-limit wait",
    )


async def report_run(session: AsyncSession, run: Run, body: str, *, outcome: str) -> str | None:
    """Report what happened to a run to its chat. Returns the conversation to
    deliver. When the agent no longer answers the person, Druks says ``outcome`` itself
    and no turn runs. The line names the run as a notification does, and links to it when
    the installation has an endpoint."""
    conversation = await session.get(Conversation, run.conversation_id)
    if not conversation.is_active:
        logger.info(
            "Druks does not report run %s to deleted conversation %s.", run.id, conversation.id
        )
        return
    # The agent can change owner or turn private after the conversation began.
    if conversation.agent and not conversation.agent.is_visible_to(conversation.account):
        owner = await session.get(Account, conversation.agent.owner_id)
        text = REFUSED_RUN_MESSAGE.format(
            run=run.subject_key or run.kind,
            outcome=outcome,
            reason=PRIVATE_AGENT_MESSAGE.format(owner=owner.username),
        )
        if link := run.get_link():
            text += f" Open {link}"
        message = await conversation.create_message(session, text, role=MessageRole.ASSISTANT)
        await session.commit()
        await send_assistant_message(session, conversation, message)
        return
    return await report_outcome(session, conversation.id, body)


async def report_outcome(session: AsyncSession, conversation_id: str, body: str) -> str | None:
    """Keep the outcome in the chat. Returns the conversation to deliver, unless its
    channel runs no turns."""
    conversation = await session.get(Conversation, conversation_id)
    if not conversation.is_active:
        logger.info("Druks keeps no outcome in deleted conversation %s.", conversation_id)
        return
    await conversation.create_message(session, body, is_internal=True)
    channel = conversation.channel
    if not channel or channel.has_turns:
        return conversation.id
    return


async def get_browser_card(
    session: AsyncSession, message_id: str, account: Account
) -> tuple[Conversation, Message]:
    """The reply that shows the browser card, with its conversation, which must be the
    account's own."""
    message = await session.get(Message, message_id)
    conversation = None
    if message and message.shown_page == f"{BROWSER_CARD_PAGE}/{message.id}":
        conversation = await Conversation.get_for_account(session, message.conversation_id, account)
    if not conversation:
        raise ObjectNotFound("browser card", {"id": message_id})
    return conversation, message


async def accept_browser_card(
    session: AsyncSession, message_id: str, account: Account
) -> BrowserProfile:
    """The person accepts the browser card of a reply. Returns the profile for the
    card's site. When it is Ready, the agent of the chat now has it for this chat, and
    the turn. Else it is the person's own profile, which the person signs in to: this
    call makes it when the person has none. Raises when a later message answered the
    card. Commits."""
    conversation, message = await get_browser_card(session, message_id, account)
    if conversation.agent and not conversation.agent.is_visible_to(account):
        raise ObjectNotFound("agent", {"id": conversation.agent_id})
    host = message.browser_host
    # Under the lock, a card gives the turn back to the agent once.
    async with lock(f"chat:{conversation.id}:browser-card"):
        if await conversation.get_newest_message_id(session) != message.id:
            raise BrowserCardAnsweredError
        profile = await BrowserProfile.lookup(session, account=account, host=host)
        if profile and profile.is_ready:
            await BrowserPermission.allow(
                session, conversation_id=conversation.id, profile_id=profile.id
            )
            await conversation.create_message(
                session, BROWSER_ALLOWED_MESSAGE.format(site=profile.site), is_internal=True
            )
            await session.commit()
            await DBOS.start_workflow_async(deliver, conversation.id)
        else:
            profile = await BrowserProfile.get_or_create_own(session, account=account, host=host)
            await session.commit()
    return profile


async def write_model_message(session: AsyncSession, account_id: str) -> str | None:
    """Tell the agent of the person's Set up Druks its model, once, when the Chat Bot has a
    credential for the person. Commits. Returns Set up Druks while the message waits."""
    if onboarding := await Conversation.get_onboarding(session, account_id):
        async with lock(f"chat:{onboarding.id}:model-message"):
            message = await onboarding.get_first_internal_message(session)
            settings = await InstallationSettings.get_or_create(session)
            bot = _get_bot(onboarding)
            _, model, billing = await get_agent_execution(
                session,
                bot.id,
                settings=settings,
                subscription_provider=onboarding.account.chat_subscription,
            )
            if (
                not message
                and await onboarding.get_onboarding_steps_done(session)
                < onboarding.onboarding_steps
                and await has_credential(session, model, billing, account_id=account_id)
            ):
                message = await onboarding.create_message(
                    session, MODEL_MESSAGE.format(model=model), is_internal=True
                )
                await session.commit()
        if message and message.state == MessageState.PENDING:
            return onboarding.id


async def name_conversation(
    session: AsyncSession, conversation: Conversation, naming: asyncio.Task
) -> None:
    """Save the name the harness gave. A failed call leaves the conversation unnamed, and
    the next turn asks again: a name is never worth failing a delivery."""
    with suppress(asyncssh.Error, OSError):
        result = await naming
        if result.returncode == 0 and result.stdout.strip():
            conversation.title = result.stdout.strip()[:80]
            await session.commit()
            await publish(conversation.id, {"type": "messages"})


@DBOS.workflow(name=CANCEL_TURNS_WORKFLOW)
async def cancel_turns(conversation_id: str) -> None:
    async def cancel() -> None:
        await publish(conversation_id, {"type": "messages"})
        async with step_session() as session:
            conversation = await session.get(Conversation, conversation_id)
            message = await session.scalar(
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.state == MessageState.DELIVERED,
                )
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(1)
            )
            if message:
                with suppress(ChatSandboxGone):
                    await cancel_turn(session, conversation, message)
            await session.execute(
                update(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.state.in_(
                        (MessageState.PENDING, MessageState.DEFERRED, MessageState.DELIVERED)
                    ),
                )
                .values(state=MessageState.CANCELLED)
            )

    await DBOS.run_step_async(
        StepOptions(name="chat.cancel_turns.cancel", retries_allowed=True, max_attempts=5),
        cancel,
    )


async def cancel_turn(session: AsyncSession, conversation: Conversation, message: Message) -> None:
    is_cancelled = await message.cancel_pending(session)
    await session.commit()
    if is_cancelled:
        await publish(conversation.id, {"type": "messages"})
    else:
        await session.refresh(message)
        await session.commit()
        if message.state == MessageState.DELIVERED:
            host = await get_running_sandbox(
                session, conversation.account_id, scoped_to=conversation.scoped_to
            )
            try:
                await Bridge(host).request(
                    "cancel", conversationId=conversation.id, messageId=message.id
                )
            finally:
                await host.aclose()
