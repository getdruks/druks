import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import connect_anthropic_subscription, publish_turn_text
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.constants import DELIVER_REPLY_WORKFLOW, DELIVERY_FAILED_MESSAGE
from druks.chat.enums import MessageRole, MessageState
from druks.chat.exceptions import ChatBridgeError
from druks.chat.models import Conversation, Message
from druks.database import session_scope
from druks.durable.dbos_state import workflow_status
from druks.files.datastructures import File
from druks.files.models import FileRecord
from druks.harnesses.exceptions import HarnessNotConnectedError
from druks.registry import channel_registry, service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.settings import Urls
from druks.testing import asgi_client, configure_app_for_test, make_settings
from sqlalchemy import select


@pytest.mark.parametrize(
    "source,held,expected_replies",
    [
        (
            "web",
            False,
            [
                ("Found it.", "delivered", "claude", False),
                (DELIVERY_FAILED_MESSAGE, "pending", None, False),
            ],
        ),
        (
            "slack",
            False,
            [
                ("Found it.", "delivered", "claude", False),
                (DELIVERY_FAILED_MESSAGE, "pending", None, True),
            ],
        ),
        ("slack", True, [("Found it.", "delivered", "claude", False)]),
    ],
)
async def test_a_failed_delivery_ends_the_turn_and_the_pending_messages_and_says_why(
    druks_db, monkeypatch, source, held, expected_replies
):
    account = await Account.get_or_create(druks_db, "op@example.com")
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Read the run")
    delivered = await conversation.get_unanswered_message(druks_db)
    delivered.state = MessageState.DELIVERED
    delivered.harness = "claude"
    pending = await conversation.create_message(druks_db, "And its logs")
    conversation.source = source
    if source != "web":
        connection = await VaultSecret.store(
            druks_db,
            service_registry.get(source).secret_kind,
            Audience.service(source),
            identity={},
            secrets={},
        )
        conversation.connection_id = connection.id
    await druks_db.commit()

    async def run_inline(options, function, *args):
        return await function(*args)

    monkeypatch.setattr(service, "step_session", session_scope)
    monkeypatch.setattr(service.DBOS, "run_step_async", run_inline)
    monkeypatch.setattr(service, "get_turn_sandbox", AsyncMock(side_effect=ChatBridgeError("down")))
    monkeypatch.setattr(Conversation, "is_held", AsyncMock(return_value=held))
    show_working = AsyncMock()
    monkeypatch.setattr(channel_registry.get("slack"), "show_working", show_working)
    await publish_turn_text(conversation.id, delivered.id, ["Found ", "it."])

    await inspect.unwrap(service.deliver)(conversation.id)

    await druks_db.refresh(delivered)
    await druks_db.refresh(pending)
    await druks_db.refresh(conversation)
    assert (delivered.state, pending.state) == (MessageState.INTERRUPTED, MessageState.FAILED)
    assert not conversation.active_message_id
    saved_replies = await druks_db.scalars(
        select(Message)
        .where(Message.role == MessageRole.ASSISTANT)
        .order_by(Message.created_at, Message.id)
    )
    queued = set(
        await druks_db.scalars(
            select(workflow_status.c.workflow_uuid).where(
                workflow_status.c.workflow_uuid.startswith(f"{DELIVER_REPLY_WORKFLOW}:")
            )
        )
    )
    message_names = {delivered.id: "delivered", pending.id: "pending"}
    assert [
        (
            reply.body,
            message_names[reply.reply_to],
            reply.harness,
            f"{DELIVER_REPLY_WORKFLOW}:{reply.id}" in queued,
        )
        for reply in saved_replies
    ] == expected_replies
    # The retry failed before it followed the turn, so Druks clears the channel's sign.
    assert [(args[2].id, kwargs) for args, kwargs in show_working.await_args_list] == (
        [(delivered.id, {"is_working": False})] if source == "slack" else []
    )


async def test_a_queued_reply_goes_to_no_chat_that_a_person_took_over(druks_db, monkeypatch):
    account = await Account.get_or_create(druks_db, "op@example.com")
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Read the run")
    conversation.source = "slack"
    connection = await VaultSecret.store(
        druks_db,
        service_registry.get("slack").secret_kind,
        Audience.service("slack"),
        identity={},
        secrets={},
    )
    conversation.connection_id = connection.id
    reply = await conversation.create_message(druks_db, "Done.", role=MessageRole.ASSISTANT)
    await druks_db.commit()
    send_reply = AsyncMock()
    monkeypatch.setattr(channel_registry.get("slack"), "send_reply", send_reply)
    monkeypatch.setattr(service, "step_session", session_scope)
    monkeypatch.setattr(Conversation, "is_held", AsyncMock(return_value=True))

    await service.send_reply(conversation.id, reply.id)

    send_reply.assert_not_awaited()


AGENT = {
    "name": "Security engineer",
    "description": "Reviews changes for security problems.",
    "instructions": "Answer as a security engineer.",
    "skills": [],
    "services": [],
    "harness": "claude",
    "model": "anthropic/claude-opus-4-7",
}
NOT_CONNECTED_REPLY = (
    "The agent cannot run: connect your Anthropic subscription in Settings → Providers."
)


@pytest.mark.parametrize(
    "kind,endpoint,body",
    [
        (
            AccountKind.OPERATOR,
            "https://druks.example.com/",
            f"{NOT_CONNECTED_REPLY} Open https://druks.example.com/settings/providers",
        ),
        (AccountKind.OPERATOR, "", NOT_CONNECTED_REPLY),
        (AccountKind.BOT, "https://druks.example.com/", DELIVERY_FAILED_MESSAGE),
        (AccountKind.BOT_ADMIN, "https://druks.example.com/", DELIVERY_FAILED_MESSAGE),
    ],
)
async def test_a_turn_with_no_connected_provider_names_the_fix_to_the_operator_side(
    druks_db, monkeypatch, kind, endpoint, body
):
    account = await Account.get_or_create(druks_db, "op@example.com")
    if kind != AccountKind.OPERATOR:
        account = await Account.create_for_bot(druks_db, kind)
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Hi")
    conversation.source = "slack"
    connection = await VaultSecret.store(
        druks_db,
        service_registry.get("slack").secret_kind,
        Audience.service("slack"),
        identity={},
        secrets={},
    )
    conversation.connection_id = connection.id
    await druks_db.commit()

    async def run_inline(options, function, *args):
        return await function(*args)

    monkeypatch.setattr(service, "step_session", session_scope)
    monkeypatch.setattr(service.DBOS, "run_step_async", run_inline)
    monkeypatch.setattr(service, "get_agent", AsyncMock(return_value=("chat.bot", "", ())))
    not_connected = HarnessNotConnectedError(
        "connect your Anthropic subscription in Settings → Providers."
    )
    monkeypatch.setattr(service, "get_config", AsyncMock(side_effect=not_connected))
    monkeypatch.setattr(
        service, "get_settings", lambda: SimpleNamespace(urls=Urls(endpoint=endpoint))
    )
    monkeypatch.setattr(channel_registry.get("slack"), "send_reply", AsyncMock())

    await inspect.unwrap(service.deliver)(conversation.id)

    reply = await druks_db.scalar(select(Message).where(Message.role == MessageRole.ASSISTANT))
    assert reply.body == body


async def test_retry_keeps_the_attachment_and_the_failed_history(druks_db, monkeypatch, tmp_path):
    account = await Account.get_or_create(druks_db, "op@example.com")
    conversation = await Conversation.create(druks_db, account_id=account.id, body="")
    message = await conversation.get_unanswered_message(druks_db)
    file = FileRecord(
        app="chat",
        name="photo.png",
        content_type="image/png",
        size=5,
        sha256="a" * 64,
        uploaded_by=account.id,
    )
    druks_db.add(file)
    await druks_db.flush()
    message.file = File(id=file.id, name=file.name, content_type=file.content_type, size=file.size)
    message.state = MessageState.FAILED
    await druks_db.commit()
    started = AsyncMock()
    monkeypatch.setattr("druks.chat.routes.DBOS.start_workflow_async", started)
    app = configure_app_for_test(settings=make_settings(tmp_path))

    async with asgi_client(app) as client:
        response = await client.post(
            f"/api/apps/chat/conversations/{conversation.id}/messages/{message.id}/retry"
        )

    assert response.status_code == 202
    assert response.json()["id"] != message.id
    assert response.json()["body"] == ""
    assert response.json()["state"] == "pending"
    assert response.json()["file"]["id"] == file.id
    await druks_db.refresh(message)
    assert message.state == MessageState.FAILED
    started.assert_awaited_once()


@pytest.mark.parametrize(
    "other_account,state,status",
    [(True, "failed", 404), (False, "replied", 409)],
)
async def test_retry_requires_ownership_and_a_retryable_message(
    druks_db, monkeypatch, tmp_path, other_account, state, status
):
    account = await Account.get_or_create(
        druks_db, "other@example.com" if other_account else "op@example.com"
    )
    conversation = await Conversation.create(druks_db, account_id=account.id, body="Read the run")
    message = await conversation.get_unanswered_message(druks_db)
    message.state = state
    await druks_db.commit()
    started = AsyncMock()
    monkeypatch.setattr("druks.chat.routes.DBOS.start_workflow_async", started)
    app = configure_app_for_test(settings=make_settings(tmp_path))

    async with asgi_client(app) as client:
        response = await client.post(
            f"/api/apps/chat/conversations/{conversation.id}/messages/{message.id}/retry"
        )

    assert response.status_code == status
    started.assert_not_awaited()


async def test_a_turn_fails_without_a_retry_once_a_public_agent_turns_private(
    druks_db, monkeypatch
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    agent = await Agent.create(druks_db, owner=owner, **{**AGENT, "is_private": False})
    conversation = await Conversation.create(
        druks_db, account_id=other.id, body="Review this", agent_id=agent.id
    )
    await agent.update(druks_db, editor=owner, is_private=True)
    message = await conversation.get_unanswered_message(druks_db)
    await druks_db.commit()

    async def run_inline(options, function, *args):
        return await function(*args)

    monkeypatch.setattr(service, "step_session", session_scope)
    monkeypatch.setattr(service.DBOS, "run_step_async", run_inline)

    await inspect.unwrap(service.deliver)(conversation.id)

    await druks_db.refresh(message)
    assert message.state == MessageState.FAILED
    reply = await druks_db.scalar(select(Message).where(Message.reply_to == message.id))
    assert reply.body == (
        "The agent cannot answer: "
        "Only the agent's owner, owner@example.com, can talk to a private agent."
    )


async def test_a_public_agent_turn_with_no_api_key_and_no_unattended_subscription_names_both_fixes(
    druks_db, monkeypatch
):
    # The first account is the unattended one.
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    await druks_db.commit()
    # The asker's own subscription must not stand in for the missing ones.
    asker = await Account.get(
        druks_db, id=(await connect_anthropic_subscription("ana@example.com")).account_id
    )
    agent = await Agent.create(druks_db, owner=owner, **{**AGENT, "is_private": False})
    conversation = await Conversation.create(
        druks_db, account_id=asker.id, body="Review this", agent_id=agent.id
    )
    message = await conversation.get_unanswered_message(druks_db)
    await druks_db.commit()

    async def run_inline(options, function, *args):
        return await function(*args)

    monkeypatch.setattr(service, "step_session", session_scope)
    monkeypatch.setattr(service.DBOS, "run_step_async", run_inline)
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(urls=Urls(endpoint="")))

    await inspect.unwrap(service.deliver)(conversation.id)

    await druks_db.refresh(message)
    assert message.state == MessageState.FAILED
    reply = await druks_db.scalar(select(Message).where(Message.reply_to == message.id))
    assert reply.body == (
        "The agent cannot run: add the Anthropic API key, or connect the unattended "
        "account's Anthropic subscription, in Settings → Providers."
    )


async def test_a_public_agent_on_a_harness_with_no_subscription_asks_only_for_the_api_key(
    druks_db, monkeypatch
):
    subscription = await connect_anthropic_subscription("owner@example.com")
    owner = await Account.get(druks_db, id=subscription.account_id)
    agent = await Agent.create(
        druks_db, owner=owner, **{**AGENT, "harness": "opencode", "is_private": False}
    )
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Review this", agent_id=agent.id
    )
    message = await conversation.get_unanswered_message(druks_db)
    await druks_db.commit()

    async def run_inline(options, function, *args):
        return await function(*args)

    monkeypatch.setattr(service, "step_session", session_scope)
    monkeypatch.setattr(service.DBOS, "run_step_async", run_inline)
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(urls=Urls(endpoint="")))

    await inspect.unwrap(service.deliver)(conversation.id)

    await druks_db.refresh(message)
    assert message.state == MessageState.FAILED
    reply = await druks_db.scalar(select(Message).where(Message.reply_to == message.id))
    assert reply.body == (
        "The agent cannot run: add the Anthropic API key in Settings → Providers."
    )


async def test_a_public_agent_never_answers_a_bot_account_on_a_subscription(druks_db, monkeypatch):
    subscription = await connect_anthropic_subscription("owner@example.com")
    owner = await Account.get(druks_db, id=subscription.account_id)
    agent = await Agent.create(druks_db, owner=owner, **{**AGENT, "is_private": False})
    # Strangers on a public number write under its bot account.
    stranger = await Account.create_for_bot(druks_db, AccountKind.BOT)
    conversation = await Conversation.create(
        druks_db, account_id=stranger.id, body="Review this", agent_id=agent.id
    )
    message = await conversation.get_unanswered_message(druks_db)
    await druks_db.commit()

    async def run_inline(options, function, *args):
        return await function(*args)

    record_failed = AsyncMock(wraps=service.record_failed)
    monkeypatch.setattr(service, "step_session", session_scope)
    monkeypatch.setattr(service.DBOS, "run_step_async", run_inline)
    monkeypatch.setattr(service, "record_failed", record_failed)
    monkeypatch.setattr(service, "get_agent", AsyncMock(return_value=("chat.bot", "", ())))

    await inspect.unwrap(service.deliver)(conversation.id)

    await druks_db.refresh(message)
    assert message.state == MessageState.FAILED
    # A stranger reads only that the reply is unavailable.
    assert record_failed.await_args.args[1] == (
        "The agent cannot run: A public Bot cannot use subscription billing. Select API key "
        "billing, and add the Anthropic API key in Settings → Providers. Send the message "
        "again to retry."
    )
