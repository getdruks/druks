from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import IDENTITY_HEADER, header_client, seed_call, seed_note_run
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat.enums import ConversationSource, MessageRole
from druks.chat.models import Conversation, Turn
from druks.harnesses.models import ProviderCatalog
from druks.services.exceptions import ServiceNotConnectedError
from druks.testing import seed_run
from sqlalchemy import event
from sqlalchemy.engine import Engine


async def test_list_supplies_weekly_facts_without_private_conversation_data(
    tmp_path: Path, druks_db, monkeypatch
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    member.timezone = "Pacific/Kiritimati"
    run_owner = await Account.get_or_create(druks_db, "runs@example.com")
    excluded = await Account.get_or_create(druks_db, "excluded@example.com")
    agent = Agent(
        name="Security engineer",
        description="Reviews code",
        instructions="Read the diff.",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=owner.id,
        is_private=False,
        channel_id="C1",
    )
    quiet = Agent(
        name="Quiet",
        description="No asks",
        instructions="Wait.",
        skills=[],
        harness="claude",
        model=agent.model,
        owner_id=member.id,
        is_private=True,
    )
    druks_db.add_all([agent, quiet])
    await druks_db.flush()
    await ProviderCatalog.create(
        druks_db, "anthropic", [{"id": agent.model, "label": "Claude Opus 4.7"}], label="Anthropic"
    )
    billing = AsyncMock(
        return_value={"method": "subscription", "provider_label": "Anthropic", "account": member}
    )
    monkeypatch.setattr(Agent, "get_billing", billing)
    monday = datetime(2026, 11, 15, 10, tzinfo=UTC)
    now = datetime(2026, 11, 17, 12, tzinfo=UTC)
    clock = Mock(wraps=datetime)
    clock.now.side_effect = lambda timezone: now.astimezone(timezone)
    monkeypatch.setattr("druks.agents.routes.datetime", clock)
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_channel_names",
        AsyncMock(return_value={"C1": "security"}),
    )
    conversations = {}
    for person in (owner, member, run_owner, excluded):
        conversation = Conversation(account_id=person.id, agent_id=agent.id, title="Private title")
        druks_db.add(conversation)
        conversations[person.id] = conversation
    await druks_db.flush()
    conversations[member.id].source = ConversationSource.SLACK
    asks = [
        (owner, monday, MessageRole.USER, False, 0.1),
        (owner, monday + timedelta(hours=1), MessageRole.USER, False, 0.3),
        (member, monday + timedelta(hours=36), MessageRole.USER, False, 0.2),
        (excluded, monday - timedelta(microseconds=1), MessageRole.USER, False, 8.0),
        (excluded, monday + timedelta(hours=40), MessageRole.USER, True, 0.4),
        (excluded, monday + timedelta(hours=41), MessageRole.ASSISTANT, False, 0.0),
    ]
    for person, created_at, role, is_internal, cost in asks:
        conversation = conversations[person.id]
        message = await conversation.create_message(
            druks_db, "Private message", role=role, is_internal=is_internal
        )
        message.created_at = created_at
        if role == MessageRole.USER:
            druks_db.add(
                Turn(
                    id=message.id,
                    conversation_id=conversation.id,
                    agent_id=agent.id,
                    account_id=person.id,
                    model=agent.model,
                    cost_usd=cost,
                    created_at=created_at,
                )
            )
    run = await seed_note_run(druks_db, account_id=run_owner.id)
    run.conversation_id = conversations[run_owner.id].id
    run.created_at = monday
    (await seed_call(druks_db, run, "first")).cost_usd = 1.0
    (await seed_call(druks_db, run, "second")).cost_usd = 2.0
    old_run = await seed_note_run(druks_db, account_id=excluded.id)
    old_run.conversation_id = conversations[excluded.id].id
    old_run.created_at = monday - timedelta(microseconds=1)
    (await seed_call(druks_db, old_run, "old")).cost_usd = 16.0
    hidden_run = await seed_run(druks_db, kind="unavailable.workflow", account_id=excluded.id)
    hidden_run.conversation_id = conversations[excluded.id].id
    hidden_run.created_at = monday + timedelta(hours=42)
    (await seed_call(druks_db, hidden_run, "hidden")).cost_usd = 32.0
    await druks_db.flush()

    statements = []

    def record(connection, cursor, statement, parameters, context, executemany):
        if any(table in statement for table in ("agent_calls", "chat_turns", "chat_messages")):
            statements.append(statement)

    with header_client(tmp_path) as client:
        event.listen(Engine, "before_cursor_execute", record)
        try:
            response = client.get("/api/agents", headers={IDENTITY_HEADER: member.username})
        finally:
            event.remove(Engine, "before_cursor_execute", record)

    assert response.status_code == 200
    assert len(statements) == 3
    assert billing.await_count == 1
    rows = {row["id"]: row for row in response.json()}
    row = rows[agent.id]
    assert row["activity"] == {
        "runs": 1,
        "costUsd": pytest.approx(4.0),
        "people": 3,
        "lastAskAt": (monday + timedelta(hours=36)).isoformat().replace("+00:00", "Z"),
    }
    assert row["owner"]["id"] == owner.id
    assert row["modelLabel"] == "Claude Opus 4.7"
    assert row["channelName"] == "security"
    assert not row["billing"]
    assert rows[quiet.id]["billing"]["account"]["id"] == member.id
    assert rows[quiet.id]["activity"] == {"runs": 0, "costUsd": 0.0, "people": 0, "lastAskAt": None}
    for private_value in (
        "Private title",
        "Private message",
        excluded.username,
        run_owner.username,
        *(conversation.id for conversation in conversations.values()),
    ):
        assert private_value not in response.text


@pytest.mark.parametrize("error", [ServiceNotConnectedError("slack"), RuntimeError("Slack failed")])
async def test_list_keeps_agents_when_slack_and_billing_are_unavailable(
    tmp_path: Path, druks_db, monkeypatch, error: Exception
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    agent = Agent(
        name="Reviewer",
        description="Reviews code",
        instructions="Read.",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=owner.id,
        is_private=False,
        channel_id="C1",
    )
    private = Agent(
        name="Private reviewer",
        description="Reviews code",
        instructions="Read.",
        skills=[],
        harness="claude",
        model=agent.model,
        owner_id=member.id,
        is_private=True,
    )
    druks_db.add_all([agent, private])
    await druks_db.flush()
    monkeypatch.setattr(
        "druks.chat.channels.slack.channel.SlackChannel.list_channel_names",
        AsyncMock(side_effect=error),
    )

    with header_client(tmp_path) as client:
        response = client.get("/api/agents", headers={IDENTITY_HEADER: member.username})

    assert response.status_code == 200
    rows = {row["id"]: row for row in response.json()}
    assert not rows[agent.id]["channelName"]
    assert not rows[private.id]["billing"]
