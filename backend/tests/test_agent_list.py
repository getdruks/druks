import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import IDENTITY_HEADER, header_client, seed_call, seed_note_run
from druks.accounts.models import Account
from druks.agents.constants import AGENT_EVENT
from druks.agents.models import Agent, AgentChannel
from druks.apps import loader
from druks.chat.enums import ConversationSource, MessageRole
from druks.chat.models import Conversation
from druks.durable.dbos_state import workflow_events
from druks.harnesses.models import ProviderCatalog
from druks.registry import get_workflow
from druks.services.exceptions import ServiceNotConnectedError
from druks.testing import seed_run
from test_agents import AGENT

TIP_FILE = """\
apiVersion: druks/v1
kind: Workflow
name: daily-tip-note
agent: python-tips
runs:
  onDemand: true
instructions:
  - name: write_tip
    prompt: Write one tip.
    outputs:
      - {name: tip, type: text}
steps:
  - {name: write, instruction: write_tip}
"""


async def test_list_supplies_weekly_facts_without_private_conversation_data(
    tmp_path: Path, druks_db, monkeypatch
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    run_owner = await Account.get_or_create(druks_db, "runs@example.com")
    excluded = await Account.get_or_create(druks_db, "excluded@example.com")
    agent = Agent(
        name="Security engineer",
        slug="security-engineer",
        description="Reviews code",
        instructions="Read the diff.",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=owner.id,
        is_private=False,
        channels=[AgentChannel(source="slack", room_id="C1")],
    )
    quiet = Agent(
        name="Quiet",
        slug="quiet",
        description="No asks",
        instructions="Wait.",
        skills=[],
        services=[],
        harness="claude",
        model=agent.model,
        owner_id=member.id,
        is_private=True,
    )
    druks_db.add_all([agent, quiet])
    await druks_db.flush()
    quiet.parent_id = agent.id
    await ProviderCatalog.create(
        druks_db, "anthropic", [{"id": agent.model, "label": "Claude Opus 4.7"}], label="Anthropic"
    )
    billing = AsyncMock(
        return_value={"method": "subscription", "provider_label": "Anthropic", "account": member}
    )
    monkeypatch.setattr(Agent, "get_billing", billing)
    now = datetime(2026, 11, 17, 12, tzinfo=UTC)
    since = now - timedelta(days=7)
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
        (owner, since, MessageRole.USER, False, 0.1),
        (owner, since + timedelta(hours=1), MessageRole.USER, False, 0.3),
        (member, since + timedelta(hours=36), MessageRole.USER, False, 0.2),
        (excluded, since - timedelta(microseconds=1), MessageRole.USER, False, 8.0),
        (excluded, since + timedelta(hours=40), MessageRole.USER, True, 0.4),
        (excluded, since + timedelta(hours=41), MessageRole.ASSISTANT, False, 0.0),
    ]
    for person, created_at, role, is_internal, cost in asks:
        conversation = conversations[person.id]
        message = await conversation.create_message(
            druks_db, "Private message", role=role, is_internal=is_internal
        )
        message.created_at = created_at
        message.cost_usd = cost
    run = await seed_note_run(druks_db, account_id=run_owner.id)
    run.conversation_id = conversations[run_owner.id].id
    run.created_at = since
    (await seed_call(druks_db, run, "first")).cost_usd = 1.0
    (await seed_call(druks_db, run, "second")).cost_usd = 2.0
    old_run = await seed_note_run(druks_db, account_id=excluded.id)
    old_run.conversation_id = conversations[excluded.id].id
    old_run.created_at = since - timedelta(microseconds=1)
    (await seed_call(druks_db, old_run, "old")).cost_usd = 16.0
    hidden_run = await seed_run(druks_db, kind="unavailable.workflow", account_id=excluded.id)
    hidden_run.conversation_id = conversations[excluded.id].id
    hidden_run.created_at = since + timedelta(hours=42)
    (await seed_call(druks_db, hidden_run, "hidden")).cost_usd = 32.0
    await druks_db.flush()

    with header_client(tmp_path) as client:
        response = client.get("/api/agents", headers={IDENTITY_HEADER: member.username})

    assert response.status_code == 200
    rows = {row["id"]: row for row in response.json()}
    row = rows[agent.id]
    assert row["activity"] == {
        "runs": 4,
        "costUsd": pytest.approx(4.0),
        "people": 3,
        "lastAskAt": (since + timedelta(hours=36)).isoformat().replace("+00:00", "Z"),
    }
    assert row["owner"]["id"] == owner.id
    assert row["modelLabel"] == "Claude Opus 4.7"
    assert row["channelName"] == "security"
    assert not row["billing"]
    assert rows[quiet.id]["parentId"] == agent.id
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


async def test_a_channel_without_an_address_has_no_name(druks_db, druks_client):
    agent = (await druks_client.post("/api/agents", json=AGENT)).json()
    druks_db.add(AgentChannel(agent_id=agent["id"], source="slack"))
    await druks_db.flush()

    [row] = (await druks_client.get("/api/agents")).json()

    assert row["channels"][0]["name"] is None
    assert row["channelName"] is None


@pytest.mark.parametrize("error", [ServiceNotConnectedError("slack"), RuntimeError("Slack failed")])
async def test_list_keeps_agents_when_slack_and_billing_are_unavailable(
    tmp_path: Path, druks_db, monkeypatch, error: Exception
):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    agent = Agent(
        name="Reviewer",
        slug="reviewer",
        description="Reviews code",
        instructions="Read.",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=owner.id,
        is_private=False,
        channels=[AgentChannel(source="slack", room_id="C1")],
    )
    private = Agent(
        name="Private reviewer",
        slug="private-reviewer",
        description="Reviews code",
        instructions="Read.",
        skills=[],
        services=[],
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


async def test_a_workflow_that_works_as_the_agent_counts_each_run_once(manifests, druks_db):
    (manifests / "daily-tip-note.yaml").write_text(TIP_FILE)
    loader.load_installed_apps()
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    agent = Agent(
        name="Python tips",
        slug="python-tips",
        description="Writes a tip",
        instructions="Write one tip.",
        skills=[],
        services=[],
        harness="opencode",
        model="infomaniak/moonshotai/Kimi-K2.6",
        owner_id=owner.id,
        is_private=False,
    )
    druks_db.add(agent)
    await druks_db.flush()
    chat = Conversation(account_id=owner.id, agent_id=agent.id, title="Tips")
    druks_db.add(chat)
    await druks_db.flush()
    scheduled = await seed_run(druks_db, kind="daily-tip-note", account_id=owner.id)
    (await seed_call(druks_db, scheduled, "write_tip")).cost_usd = 1.5
    asked = await seed_run(druks_db, kind="daily-tip-note", account_id=owner.id)
    asked.conversation_id = chat.id
    (await seed_call(druks_db, asked, "write_tip")).cost_usd = 2.0
    await druks_db.execute(
        workflow_events.insert(),
        [
            {
                "workflow_uuid": run.id,
                "key": AGENT_EVENT,
                "serialization": "portable_json",
                "value": json.dumps(agent.id),
            }
            for run in (scheduled, asked)
        ],
    )
    await druks_db.flush()

    activity = await Agent.list_activity(
        druks_db,
        [agent],
        workflows=[get_workflow("daily-tip-note")],
        since=datetime.now(UTC) - timedelta(days=7),
    )

    assert activity[agent.id]["runs"] == 2
    assert activity[agent.id]["cost_usd"] == pytest.approx(3.5)
