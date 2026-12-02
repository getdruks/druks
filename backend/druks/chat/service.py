import asyncio
import base64
import hashlib
import json
import logging
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from datetime import datetime, timedelta
from operator import attrgetter
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import asyncssh
from dbos import DBOS, StepOptions
from drukbox_sdk.exceptions import SandboxAPIError
from pydantic_core import to_json
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.enums import AccountKind
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.exceptions import PermissionDenied
from druks.files.constants import MAX_UPLOAD_BYTES
from druks.files.datastructures import File
from druks.files.storage import get_file_storage
from druks.harnesses.config import AgentConfig, get_config, has_credential
from druks.harnesses.exceptions import (
    AgentConfigError,
    HarnessError,
    HarnessInvalidOutputError,
    HarnessNotConnectedError,
    HarnessSandboxProvisioningError,
    Retry,
)
from druks.harnesses.registry import get_harness, get_harnesses
from druks.locks import lock
from druks.mcp import models as mcp_models
from druks.mcp.enums import AllowedTools, Credential, Toolkit
from druks.mcp.helpers import get_bearer_token_env_var
from druks.mcp.inbound import get_druks_account_token, get_druks_mcp_server
from druks.mcp.server import get_tool_name
from druks.models import Base
from druks.notifications.models import Notification
from druks.notifications.outbox import close_questions, queue_send
from druks.prompts import render_prompt
from druks.redis import get_client
from druks.registry import get_app, iter_apps, service_registry
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import McpServer
from druks.sandbox.exceptions import HostGone, SandboxError
from druks.sandbox.host import Host
from druks.sandbox.layout import get_remote_home, get_work_root
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.sandbox.templates import get_template_id
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection
from druks.services.exceptions import ServiceNotConnectedError
from druks.settings import get_settings
from druks.user_settings.models import InstallationSettings, SettingsOverride
from druks.workspaces import Workspace

from .bots.base import Bot
from .bots.constants import ADMIN_PROMPT, ADMIN_TOOLS, THREAD_PROMPT, THREAD_TOOLS
from .bridge import Bridge
from .constants import (
    BRIDGE_SETTLED_STATUSES,
    CANCEL_TURNS_WORKFLOW,
    CANCELLED_MESSAGE,
    CHAT_KEY_NAME,
    CONVERSATION_HEADER,
    DELIVERY_FAILED_MESSAGE,
    FAILURE_MESSAGE,
    INTERNAL_MESSAGES_PROMPT,
    INTERRUPTED_MESSAGE,
    MODEL_MESSAGE,
    NAMING_PROMPT,
    NO_ANSWER_MESSAGE,
    NO_RESULT_MESSAGE,
    NO_RESULT_ON_SUBJECT_MESSAGE,
    ONBOARDING_PROMPT,
    ONBOARDING_STEPS,
    POST_CANCEL_WORKFLOW,
    QUOTA_RESUMED_MESSAGE,
    QUOTA_WAIT_MESSAGE,
    REFUSED_RUN_MESSAGE,
    REPLY_TIMEOUT_SECONDS,
    RESULT_MESSAGE,
    TIME_MESSAGE,
    TRANSCRIPTION_FAILED_MESSAGE,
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
    if await Conversation.get_or_none(session, conversation.id):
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
    session: AsyncSession, conversation: Conversation, *, sign_ins: Sequence[dict] = ()
) -> tuple[str, str, AllowedTools]:
    """The conversation's agent: its Bot's id, its system prompt, and the tools its key
    allows. ``sign_ins`` are the facts of ``list_sign_ins``, for an operator."""
    account_type = conversation.account.kind
    bot = _get_bot(conversation)
    template = bot.prompt
    if account_type == AccountKind.BOT_ADMIN:
        template = ADMIN_PROMPT
    is_shared_thread = bool(conversation.thread_id) and conversation.channel.has_readable_threads
    usable_apps = await conversation.account.list_usable_apps()
    context = {
        "source": conversation.source,
        "thread_id": conversation.thread_id,
        "is_shared_thread": is_shared_thread,
        "sign_ins": sign_ins,
        "apps": [app for app in usable_apps if app.description and not app.builtin],
        "unusable_apps": [app for app in iter_apps() if app not in usable_apps],
    }
    if conversation.connection:
        context.update(await conversation.channel.get_prompt_context(session, conversation))
    prompt = await render_prompt(template, **context)
    if is_shared_thread and account_type in (AccountKind.BOT, AccountKind.BOT_ADMIN):
        prompt = f"{prompt}\n\n{THREAD_PROMPT}"
    if conversation.agent:
        prompt = f"{prompt}\n\n{conversation.agent.instructions}"
    if conversation.kind == ConversationKind.ONBOARDING:
        prompt = f"{prompt}\n\n{await render_prompt(ONBOARDING_PROMPT)}"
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


async def list_sign_ins(session: AsyncSession, account_id: str) -> list[dict]:
    """What an operator's agent reaches, as prompt facts: each enabled MCP server and
    each service whose sign-in rides into the sandbox."""
    sign_ins = {}
    for access in await mcp_models.McpServer.list_access(session, account_id):
        if access.is_enabled:
            if access.service:
                title = service_registry.get(access.service).title
            else:
                title = access.name
            sign_ins[access.service or access.name] = {
                "title": title,
                "host": "",
                "credential": access.credential,
                "connected": access.has_token,
                "profile": {},
            }
    for service in service_registry.all():
        if service.host and service.Authentication.has_sign_in():
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account_id
            )
            sign_ins[service.slug] = {
                "title": service.title,
                "host": service.host,
                "credential": Credential.SERVICE_CONNECTION,
                "connected": bool(rows),
                "profile": service.get_profile(rows[0].identity) if rows else {},
            }
    return list(sign_ins.values())


async def get_chat_connections(
    session: AsyncSession, account_id: str
) -> tuple[tuple[McpServer, ...], list[SecretRef], list[Connection]]:
    """The operator's connected MCP servers and service sign-ins for a Chat box."""
    # A server the operator has not connected must not stop the chat.
    servers, refs = await Workspace.get_all_mcp_servers(
        session, None, account_id, skip_unauthenticated=True
    )
    connections = []
    for service in service_registry.all():
        if service.host and service.Authentication.has_sign_in():
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account_id
            )
            # A sandbox has one variable per service, so it holds one sign-in.
            for row in rows[:1]:
                refs.append(SecretRef(name=service.slug, secret_id=row.id, host=service.host))
                connections.append(Connection(service, row))
    return servers, refs, connections


def check_chat_harness(config: AgentConfig) -> None:
    if not config.harness_class.adapter_command:
        adapters = ", ".join(harness.name for harness in get_harnesses() if harness.adapter_command)
        raise ChatHarnessError(
            f"Chat runs on {adapters}. The Bot's settings select {config.harness_class.name}. "
            "Set its harness to one of them in Settings → Bots."
        )


async def get_reply(session: AsyncSession, account_id: str, prompt: str) -> str:
    """Answer once in the operator's Chat box, without a conversation or turn."""
    deadline = asyncio.timeout(REPLY_TIMEOUT_SECONDS)
    try:
        async with deadline:
            try:
                config = await get_config(session, get_app("chat").bot.id, account_id)
            except HarnessError as error:
                raise ChatHarnessError(f"Your Chat configuration cannot run: {error}") from error
            check_chat_harness(config)
            _, refs, _ = await get_chat_connections(session, account_id)
            try:
                host, _ = await get_sandbox(
                    session,
                    account_id,
                    scoped_to="chat",
                    config=config,
                    allowed_tools=Toolkit.ALL,
                    secret_refs=refs,
                    delete_on_cancel=True,
                )
            except TimeoutError as error:
                raise ChatBridgeError("The Chat box start check timed out. Try again.") from error
            try:
                result = await host.exec(
                    config.harness_class.reply_command(
                        prompt, model=config.model, identity=config.identity
                    ),
                    timeout=REPLY_TIMEOUT_SECONDS,
                )
                if result.returncode:
                    detail = (result.stderr.strip() or result.stdout.strip()).splitlines()
                    reason = detail[-1][:300] if detail else f"exited with {result.returncode}"
                    failure = config.harness_class.classify_failure(reason) or HarnessError
                    raise failure(reason)
                if not result.stdout.strip():
                    raise HarnessInvalidOutputError("The model returned an empty reply.")
                return result.stdout.strip()
            except HarnessError as error:
                message = f"{config.harness_class.name} could not answer: {error}"
                if error.retry != Retry.NEVER:
                    message = f"{message.rstrip('.')}. Try again."
                raise ChatHarnessError(message) from error
            finally:
                await host.aclose()
    except TimeoutError as error:
        if deadline.expired():
            raise ChatBridgeError(
                "The Chat box did not answer within three minutes. Try again."
            ) from error
        raise ChatBridgeError("The Chat box did not answer. Try again.") from error
    except (
        HarnessSandboxProvisioningError,
        ChatSandboxGone,
        SandboxError,
        SandboxAPIError,
        asyncssh.Error,
        OSError,
    ) as error:
        raise ChatBridgeError("The Chat box could not start. Try again.") from error


async def get_sandbox(
    session: AsyncSession,
    account_id: str,
    *,
    scoped_to: str,
    config: AgentConfig,
    allowed_tools: AllowedTools,
    secret_refs: list[SecretRef],
    delete_on_cancel: bool = False,
) -> tuple[Host, SandboxIdentity]:
    """The account's sandbox in this scope for a new turn: a live sandbox that holds
    the agent's current secrets, or a new one."""
    server = get_druks_mcp_server(allowed_tools=())
    token = await get_druks_account_token(session, account_id, allowed_tools, name=CHAT_KEY_NAME)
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
        if previous := await SandboxIdentity.lookup(
            session, account_id=account_id, run_id=None, scoped_to=scoped_to
        ):
            await sandbox_client.release(host_id=previous.host_id)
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
            idempotency_key=f"chat:{account_id}:{identity.id}",
            secrets={**config.secrets, **entries},
            template=template,
            identity=identity,
            delete_on_cancel=delete_on_cancel,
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
    await DBOS.run_step_async(
        StepOptions(name="chat.deliver.acknowledge", retries_allowed=True, max_attempts=5),
        acknowledge_messages,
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


async def acknowledge_messages(conversation_id: str) -> None:
    async with step_session() as session:
        conversation = await Conversation.get_or_none(session, conversation_id)
        if conversation:
            await acknowledge_pending(session, conversation)


async def deliver_turns(conversation_id: str) -> None:
    async with step_session() as session:
        conversation = await Conversation.get_or_none(session, conversation_id)
        if conversation:
            await deliver_pending(session, conversation)


async def end_turns(conversation_id: str, error_message: str) -> str | None:
    """Give the pending messages the failed state; a delivered turn runs on. On a
    live channel, also save a reply that says so, and return its id."""
    async with step_session() as session:
        conversation = await Conversation.get_or_none(session, conversation_id)
        if conversation:
            messages = await conversation.end_pending_messages(session, MessageState.FAILED)
            person_messages = [message for message in messages if not message.is_internal]
            if (
                person_messages
                and conversation.connection
                and not await conversation.is_held(session)
            ):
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
                return reply.id


async def send_reply(conversation_id: str, reply_id: str) -> None:
    async with step_session() as session:
        conversation = await Conversation.get_or_none(session, conversation_id)
        if conversation:
            reply = await session.get(Message, reply_id)
            await conversation.channel.send_reply(session, conversation, reply)


async def record_failed(conversation_id: str, error_message: str) -> None:
    reply_id = await DBOS.run_step_async(
        StepOptions(name="chat.deliver.failed"), end_turns, conversation_id, error_message
    )
    await reset_live_stream(conversation_id)
    await publish(conversation_id, {"type": "error", "detail": error_message})
    if reply_id:
        await DBOS.run_step_async(
            StepOptions(name="chat.deliver.reply", retries_allowed=True, max_attempts=5),
            send_reply,
            conversation_id,
            reply_id,
        )


async def acknowledge_pending(session: AsyncSession, conversation: Conversation) -> None:
    """Acknowledge each pending channel message. A failure only logs."""
    messages = await conversation.list_pending_messages(session)
    channel_messages = [message for message in messages if message.source_id]
    if channel_messages and not await conversation.is_held(session):
        for message in channel_messages:
            try:
                await conversation.channel.acknowledge(session, conversation, message)
            except Exception as error:
                logger.warning("Chat could not acknowledge message %s: %s", message.id, error)


async def deliver_pending(session: AsyncSession, conversation: Conversation) -> None:
    await session.commit()
    while await Conversation.get_or_none(session, conversation.id) and (
        message := await conversation.get_unanswered_message(session)
    ):
        if conversation.kind == ConversationKind.PREVIEW:
            try:
                conversation.check_preview_access(conversation.account)
            except PermissionDenied as error:
                raise ChatAgentRefusedError(f"The agent cannot answer: {error}") from error
        if message.state == MessageState.PENDING:
            if await conversation.is_held(session):
                return
            await reset_live_stream(conversation.id)
            # A bot serves outside people, so only the operator reaches the enabled MCP
            # servers and holds their own sign-ins.
            mcp_servers, secret_refs, connections, sign_ins = (), [], [], []
            if conversation.account.kind == AccountKind.OPERATOR:
                mcp_servers, secret_refs, connections = await get_chat_connections(
                    session, conversation.account_id
                )
                sign_ins = await list_sign_ins(session, conversation.account_id)
            bot_id, prompt, tools = await get_agent(session, conversation, sign_ins=sign_ins)
            # The agent can change owner or turn private after the conversation began.
            if conversation.agent and not conversation.account.can_talk_to(conversation.agent):
                raise ChatAgentRefusedError(f"The agent cannot answer: {PRIVATE_AGENT_MESSAGE}")
            try:
                if conversation.agent:
                    config = await conversation.agent.get_config(session)
                else:
                    config = await get_config(session, bot_id, conversation.account_id)
            except AgentConfigError as error:
                raise ChatHarnessError(f"The agent cannot run: {error}") from error
            except HarnessNotConnectedError as error:
                raise ChatHarnessNotConnectedError(f"The agent cannot run: {error}") from error
            check_chat_harness(config)
            host, identity = await get_sandbox(
                session,
                conversation.account_id,
                scoped_to=conversation.sandbox_scope,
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
                )
                if turn:
                    if not conversation.connection and not conversation.title:
                        naming_prompt = NAMING_PROMPT.format(message=message.body[:2000])
                        naming = asyncio.create_task(
                            host.exec(
                                config.harness_class.reply_command(naming_prompt),
                                timeout=30,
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
                session, conversation.account_id, scoped_to=conversation.sandbox_scope
            )
        except ChatSandboxGone:
            await _interrupt_turn(session, conversation)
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
) -> Message | None:
    """Start the agent, transcribe the pending voice notes, and send the pending
    messages, with the deferred messages that wait for them. Return the turn's message,
    unless a Stop or pause came first."""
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
        delivered = {
            name for name in (await host.exec(["cat", record])).stdout.splitlines() if name
        }
        if dropped := delivered - set(skills):
            await host.exec(["rm", "-rf", *(f"{folder}/{name}" for name in sorted(dropped))])
        if skills:
            await host.upload_dir(local=get_settings().skills_dir, remote=folder, members=skills)
        if delivered != set(skills):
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
        effort=config.effort,
        fastMode=config.fast_mode,
        mcpUrl=server.url,
        bearerVariable=get_bearer_token_env_var(server.name),
        # Each tool call names its conversation, so a run that it starts reports back here.
        headers=[{"name": CONVERSATION_HEADER, "value": conversation.id}],
        mcpServers=session_servers,
        **config.harness_class.get_acp_session(
            account_type,
            config.model,
            prompt,
            config.identity,
            sandbox_home,
            conversation_root,
            include_apps=config.include_apps,
        ),
    )
    expires_at = Base.utc_now() + timedelta(seconds=SANDBOX_HOST_LEASE_SECONDS)
    await sandbox_client.set_expiry(host_id=host.id, expires_at=expires_at)
    identity.expires_at = expires_at
    # The account's other conversations write this row too. Release it before the
    # transcription calls.
    await session.commit()
    messages = [message]
    if conversation.connection:
        # The sandbox can take seconds to start, and a person can take the chat over meanwhile.
        if await conversation.is_held(session):
            return
        messages = await conversation.list_pending_messages(session)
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
    # What the person writes answers the agent's open questions, so their buttons go.
    if any(not delivered.is_internal for delivered in delivered_messages):
        await close_questions(session, conversation.id)
    await session.commit()
    if delivered_messages:
        await bridge.request(
            "prompt",
            conversationId=conversation.id,
            messageId=delivered_messages[-1].id,
            content=await get_turn_content(
                host, conversation, conversation_root, delivered_messages
            ),
            timeout=timeout,
        )
        await publish(conversation.id, {"type": "messages"})
        return delivered_messages[-1]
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
        session, conversation.account_id, scoped_to=conversation.sandbox_scope
    )
    try:
        conversation_root = f"{get_work_root(host.ssh_username)}/chat/{conversation.id}"
        # The poster names the file. Only the base name joins the sandbox path.
        remote = f"{conversation_root}/files/{file_id}/{PurePosixPath(name).name}"
        with tempfile.NamedTemporaryFile() as staged:
            await asyncio.to_thread(Path(staged.name).write_bytes, content)
            await host.upload_file(local=Path(staged.name), remote=remote)
    finally:
        await host.aclose()
    return remote


async def get_turn_content(
    host: Host, conversation: Conversation, conversation_root: str, messages: list[Message]
) -> list[dict]:
    """The ACP content blocks the agent reads: the time in the timezone of the
    conversation's account, then each message's text, with
    the words of its voice note under a marker, then its file. An image travels in the
    prompt. Audio adds nothing more. Any other file goes to the conversation's folder in
    the sandbox, and the agent gets a link to it."""
    now = Base.utc_now().astimezone(ZoneInfo(conversation.account.local_timezone))
    content = [
        {"type": "text", "text": TIME_MESSAGE.format(now=now.isoformat(), timezone=now.tzinfo)}
    ]
    for message in messages:
        parts = [message.body]
        if message.transcript:
            parts += [VOICE_NOTE_MARKER, message.transcript]
        if text := "\n".join(part for part in parts if part):
            content.append({"type": "text", "text": text})
        if file := message.file:
            if file.content_type.startswith("image/") and file.size <= MAX_UPLOAD_BYTES:
                image = get_file_storage().open(file.id)
                content.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(image).decode(),
                        "mimeType": file.content_type,
                    }
                )
            elif not file.content_type.startswith("audio/"):
                # The sender names the file. Only the base name joins the sandbox path.
                name = PurePosixPath(file.name).name
                remote = f"{conversation_root}/files/{file.id}/{name}"
                await host.upload_file(local=get_file_storage().path(file.id), remote=remote)
                content.append(
                    {
                        "type": "resource_link",
                        "uri": PurePosixPath(remote).as_uri(),
                        "name": name,
                        "mimeType": file.content_type,
                    }
                )
    return content


async def _interrupt_turn(
    session: AsyncSession, conversation: Conversation, *, error: str = "", harness: str = ""
) -> None:
    """End the turn as interrupted and, on a live channel that runs turns, tell the person it
    stopped before it finished — otherwise they wait for a reply that never comes. A usage or
    rate limit names itself and points an operator at Providers, like the disconnected-provider
    reply; everyone else gets the plain line. The web chat shows its own Interrupted state."""
    messages = await conversation.end_turn(session, MessageState.INTERRUPTED)
    person_messages = [message for message in messages if not message.is_internal]
    reply = None
    if person_messages and conversation.connection and not await conversation.is_held(session):
        newest = max(person_messages, key=lambda message: (message.created_at, message.id))
        # Only an operator can change a credential, so only they get the limit and its link.
        is_operator = conversation.account.kind == AccountKind.OPERATOR
        # A missing bridge state names no harness.
        harness_class = get_harness(harness)
        failure = harness_class and harness_class.classify_failure(error)
        # A usage limit and a rate limit are the two QUOTA failures.
        if is_operator and failure and failure.retry == Retry.QUOTA:
            body = USAGE_LIMIT_INTERRUPTED_MESSAGE
            if endpoint := get_settings().urls.endpoint.rstrip("/"):
                body += f" Open {endpoint}/settings/providers"
        else:
            body = INTERRUPTED_MESSAGE
        reply = await conversation.create_message(
            session, body=body, role=MessageRole.ASSISTANT, reply_to=newest
        )
    await session.commit()
    # Before the send: a refused send must not leave a stale stream.
    await reset_live_stream(conversation.id)
    if reply:
        await conversation.channel.send_reply(session, conversation, reply)


def get_turn_cost(status: dict, cost_usd: float | None) -> float:
    """The turn's reported cost in dollars, or else the price of the tokens that its
    session files gained."""
    if cost_usd is not None:  # ast-grep-ignore: rule-2 -- Zero is a reported cost.
        return cost_usd
    if status["usage"]:
        return get_harness(status["harness"]).get_token_cost(
            status["usage"], before=status["usageBefore"]
        )
    return 0.0


async def follow_turn(
    session: AsyncSession,
    conversation: Conversation,
    message: Message,
    bridge: Bridge,
    naming: asyncio.Task | None = None,
) -> None:
    """Stream the turn's events until the agent settles, then save the reply. A new web
    conversation gets its name as soon as the harness's naming call answers."""
    redis = get_client()
    position_key = f"chat:{conversation.id}:position"
    last_cost = None
    while True:
        status = await bridge.request("status", conversationId=conversation.id)
        if status["messageId"] != message.id and status["status"] in BRIDGE_SETTLED_STATUSES:
            # The bridge never got the prompt: the turn's messages go back to pending,
            # and the delivery loop sends them again.
            await conversation.end_turn(session, MessageState.PENDING)
            await session.commit()
            return
        if status["status"] in ("missing", "interrupted"):
            if status["status"] == "interrupted" and status["messageId"] == message.id:
                _, _, cost = await bridge.reply(conversation.id, message.id, status=status)
                message.cost_usd = get_turn_cost(status, cost)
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
        saved = await redis.get(position_key)
        position = json.loads(saved) if saved else {}
        after = position["sequence"] if position.get("epoch") == status["epoch"] else 0
        events = await bridge.events(conversation.id, after)
        if conversation.kind == ConversationKind.PREVIEW:
            reported_cost = None
            if status["cost"] or status["costBefore"]:
                reported_cost = status["cost"] - status["costBefore"]
            cost = get_turn_cost(status, reported_cost)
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
                transaction.set(position_key, json.dumps(position), ex=SANDBOX_HOST_LEASE_SECONDS)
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


async def finish_turn(
    session: AsyncSession,
    conversation: Conversation,
    message: Message,
    bridge: Bridge,
    status: dict,
) -> None:
    """Save the reply and the agent's session files, and send a channel's reply to its
    person. The blocks that the agent showed in the turn follow the reply's text, and the
    question that it asked follows both. A web reply keeps the blocks and the question, and
    the web chat shows the question's choices or its fields. A channel that draws blocks
    gets the text and the blocks in one message. A channel with buttons gets the question
    in that message too, with a button for each choice's label, and a channel with inputs
    gets a form's fields as inputs. Elsewhere the reply ends with the text form of the
    blocks, then the question and its numbered choices with their descriptions, or its
    numbered fields."""
    body, tool_calls, cost = await bridge.reply(conversation.id, message.id, status=status)
    message.cost_usd = get_turn_cost(status, cost)
    if not await Conversation.get_or_none(session, conversation.id, for_share=True):
        await conversation.end_turn(session, MessageState.CANCELLED)
        await session.commit()
        await get_client().delete(
            question_key(conversation.id, message.id), blocks_key(conversation.id, message.id)
        )
        await reset_live_stream(conversation.id)
        return
    state = MessageState(status["status"])
    await conversation.end_turn(session, state)
    redis = get_client()
    saved = await redis.get(question_key(conversation.id, message.id))
    shown = await redis.get(blocks_key(conversation.id, message.id))
    ask, blocks = {}, None
    # A turn that the person stopped asks nothing and shows nothing.
    if saved and state == MessageState.REPLIED:
        # A question that the release before forms staged has no fields.
        ask = {"fields": [], **json.loads(saved)}
    if shown and state == MessageState.REPLIED:
        blocks = json.loads(shown)
    channel = conversation.channel
    question = None
    # A web conversation has no channel. Its reply keeps the question for the web chat.
    if ask and not channel:
        question = ask
    # The web chat and a channel that draws blocks keep them apart from the reply's text.
    is_stored = not channel or channel.has_blocks
    reply = await conversation.create_message(
        session,
        body,
        role=MessageRole.ASSISTANT,
        reply_to=message,
        tool_calls=tool_calls,
        question=question,
        blocks=blocks if is_stored else None,
    )
    if blocks and not is_stored:
        if reply.answer:
            reply.body += "\n\n"
        reply.body += ui.Stack(blocks).to_markdown()
    text = ui.Stack(reply.answer_blocks).to_markdown()
    separator = "\n\n" if text else ""
    is_shown = False
    if ask and channel:
        is_shown = channel.has_inputs if ask["fields"] else channel.has_buttons
    if ask and channel and not is_shown:
        # The person answers in their own words, with a choice's number or field by field.
        questions = [
            " — ".join(part for part in (choice["label"], choice["description"]) if part)
            for choice in ask["choices"]
        ] or [
            field["label"]
            + "".join(f"\n    - {option['label']}" for option in field.get("options", []))
            for field in ask["fields"]
        ]
        reply.body += (
            separator
            + ask["question"]
            + "".join(f"\n{number}. {question}" for number, question in enumerate(questions, 1))
        )
    if status["archivePath"]:
        session_file = File(path=status["archivePath"])
        await bridge.host.save_files(session, [session_file], app="chat")
        await conversation.set_session_file(session, session_file)
    await session.commit()
    await redis.delete(
        question_key(conversation.id, message.id), blocks_key(conversation.id, message.id)
    )
    await reset_live_stream(conversation.id)
    # A person who took the chat over during the turn answers it instead.
    if (
        conversation.connection
        and state == MessageState.REPLIED
        and not await conversation.is_held(session)
    ):
        if is_shown:
            choices = [
                {"id": str(number), "label": choice["label"]}
                for number, choice in enumerate(ask["choices"], 1)
            ]
            # The question starts where the reply ends, so a cut to fit takes only the reply.
            notification = await Notification.create(
                session,
                conversation_id=conversation.id,
                reason="question.asked",
                body=text + separator + ask["question"],
                blocks=reply.answer_blocks if reply.blocks else None,
                question_offset=len(text),
                actions=choices or None,
                fields=ask["fields"] or None,
            )
            await queue_send(session, notification)
            await session.commit()
        elif reply.answer or reply.blocks:
            await conversation.channel.send_reply(session, conversation, reply)
        elif message.body == NO_ANSWER_MESSAGE:
            failure = await conversation.create_message(
                session, DELIVERY_FAILED_MESSAGE, role=MessageRole.ASSISTANT, reply_to=message
            )
            await session.commit()
            await conversation.channel.send_reply(session, conversation, failure)
        else:
            await conversation.create_message(session, NO_ANSWER_MESSAGE, is_internal=True)
            await session.commit()


async def report_result(session: AsyncSession, run: Run, *, result) -> str | None:
    """Report a run's result to the chat that started it, whether or not the run waited
    for an answer. A run that returns nothing put its output where it belongs, such as a
    pull request that it opened; the chat still hears that it ended, so the agent keeps
    its promise to report back. Returns the conversation to deliver."""
    # ast-grep-ignore: rule-2 -- Zero and empty text are results; None means no result.
    if result is None and (key := run.subject_key):
        # The query can flush the run, and a flush expires subject_key's SQL expression.
        subject = await run.get_subject()
        body = NO_RESULT_ON_SUBJECT_MESSAGE.format(run=run.id, key=key, **subject)
    elif result is None:  # ast-grep-ignore: rule-2
        body = NO_RESULT_MESSAGE.format(run=run.id)
    else:
        body = RESULT_MESSAGE.format(run=run.id, result=to_json(result, fallback=str).decode())
    return await report_run(session, run, body, outcome="finished")


async def report_failure(session: AsyncSession, run: Run, *, failure: str) -> str | None:
    """Report a run's failure to the chat that started it, whether or not the run waited
    for an answer. Returns the conversation to deliver."""
    return await report_run(
        session,
        run,
        FAILURE_MESSAGE.format(run=run.id, failure=failure),
        outcome=f"failed: {failure}",
    )


@DBOS.workflow(name=POST_CANCEL_WORKFLOW)
async def post_cancel(run_id: str) -> None:
    """Post a cancelled run's report to the chat that started it. `Run.cancel` queues it
    by name."""
    conversation_id = await DBOS.run_step_async(
        StepOptions(name="chat.post_cancel.report", retries_allowed=True, max_attempts=5),
        report_cancel,
        run_id,
    )
    if conversation_id:
        await DBOS.start_workflow_async(deliver, conversation_id)


async def report_cancel(run_id: str) -> str | None:
    """Report a run's cancel and its reason to the chat that started it. Returns the
    conversation to deliver."""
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
    conversation = await Conversation.get_or_none(session, run.conversation_id)
    if conversation:
        local_time = resumes_at.astimezone(ZoneInfo(get_settings().timezone))
        notice = await conversation.create_message(
            session,
            QUOTA_WAIT_MESSAGE.format(resumes_at=local_time.strftime("%H:%M %Z")),
            role=MessageRole.ASSISTANT,
        )
        await session.commit()
        await send_assistant_message(session, conversation, notice)


async def report_quota_resume(session: AsyncSession, run: Run) -> str | None:
    """Tell the chat that started a run that it continues after its usage-limit wait.
    Returns the conversation to deliver."""
    return await report_run(
        session,
        run,
        QUOTA_RESUMED_MESSAGE.format(run=run.id),
        outcome="continues after its usage-limit wait",
    )


async def report_run(session: AsyncSession, run: Run, body: str, *, outcome: str) -> str | None:
    """Report what happened to a run to the chat that started it. Returns the conversation
    to deliver. When the agent no longer answers the person, Druks says ``outcome`` itself
    and no turn runs. The line names the run as a notification does, and links to it when
    the installation has an endpoint."""
    conversation = await Conversation.get_or_none(session, run.conversation_id)
    if conversation:
        # The agent can change owner or turn private after the conversation began.
        if conversation.agent and not conversation.account.can_talk_to(conversation.agent):
            text = REFUSED_RUN_MESSAGE.format(
                run=run.subject_key or run.kind, outcome=outcome, reason=PRIVATE_AGENT_MESSAGE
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
    conversation = await Conversation.get_or_none(session, conversation_id)
    if conversation:
        await conversation.create_message(session, body, is_internal=True)
        channel = conversation.channel
        if not channel or channel.has_turns:
            return conversation.id
        return


async def write_model_message(session: AsyncSession, account_id: str) -> str | None:
    """Tell the agent of the person's Set up Druks its model, once, when the Chat Bot has a
    credential for the person. Commits. Returns Set up Druks while the message waits."""
    if onboarding := await Conversation.get_onboarding(session, account_id):
        async with lock(f"chat:{onboarding.id}:model-message"):
            message = await onboarding.get_first_internal_message(session)
            settings = await InstallationSettings.get_or_create(session)
            bot = _get_bot(onboarding)
            model = await SettingsOverride.agent_model(session, bot.id, settings=settings)
            billing = await SettingsOverride.agent_billing(session, bot.id, settings=settings)
            if (
                not message
                and await onboarding.get_onboarding_steps_done(session) < ONBOARDING_STEPS
                and await has_credential(session, model.value, billing.value, account_id=account_id)
            ):
                message = await onboarding.create_message(
                    session, MODEL_MESSAGE.format(model=model.value), is_internal=True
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
                session, conversation.account_id, scoped_to=conversation.sandbox_scope
            )
            try:
                await Bridge(host).request(
                    "cancel", conversationId=conversation.id, messageId=message.id
                )
            finally:
                await host.aclose()
