from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import seed_note_run
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.bridge import Bridge
from druks.chat.models import Conversation, Turn
from druks.durable.models import AgentCall
from druks.harnesses.codex import CodexHarness
from druks.models import Base
from druks.testing import seed_call
from druks_field_notes.workflows import Summarize
from sqlalchemy import select


def usage_events(message_id: str, amounts: list[float | None]) -> list[dict]:
    events = []
    for sequence, amount in enumerate(amounts, 1):
        update = {"sessionUpdate": "usage_update", "used": 100, "size": 200_000}
        # ast-grep-ignore: rule-2 -- Zero is a reported cost; None omits the cost field.
        if amount is not None:
            update["cost"] = {"amount": amount, "currency": "USD"}
        events.append(
            {
                "sequence": sequence,
                "messageId": message_id,
                "notification": {"sessionId": "session", "update": update},
            }
        )
    return events


@pytest.mark.parametrize(
    ("amounts", "cost_before", "expected"),
    [([0.3, 0.7], 0.2, 0.5), ([0.0], 0.0, 0.0), ([None], 0.2, None)],
    ids=["session-growth", "reported-zero", "no-reported-cost"],
)
async def test_bridge_reads_the_turn_cost(amounts, cost_before, expected):
    bridge = Bridge(None)
    bridge.request = AsyncMock(
        side_effect=[{"events": usage_events("message", amounts)}, {"events": []}]
    )

    _, _, cost = await bridge.reply(
        "conversation",
        "message",
        status={"costBefore": cost_before},
    )

    assert cost == pytest.approx(expected)


def test_codex_prices_each_sessions_growth_at_its_model():
    previous = {
        "main.jsonl": {
            "model": "gpt-5.5",
            "tokens": {"input_tokens": 30_000, "output_tokens": 300},
        },
    }
    usage = {
        **previous,
        "child.jsonl": {
            "model": "gpt-5-mini",
            "tokens": {
                "input_tokens": 1_200_000,
                "cached_input_tokens": 200_000,
                "output_tokens": 100_000,
            },
        },
    }
    assert CodexHarness.get_token_cost(usage, before=previous) == pytest.approx(0.455)
    assert CodexHarness.get_token_cost(usage, before=usage) == 0.0


@pytest.mark.parametrize(
    ("has_agent", "state"),
    [(True, "replied"), (False, "replied"), (True, "interrupted")],
    ids=["agent", "no-agent", "interrupted"],
)
async def test_turns_record_the_person_and_increase_the_agents_weekly_cost(
    druks_db, has_agent, state
):
    person = await Account.get_or_create(druks_db, "person@example.com")
    agent_id = None
    if has_agent:
        agent = Agent(
            name="Researcher",
            description="Finds facts.",
            instructions="Find the facts.",
            skills=[],
            harness="codex",
            model="openai/gpt-5-mini",
            owner_id=person.id,
            is_private=True,
        )
        druks_db.add(agent)
        await druks_db.flush()
        agent_id = agent.id
    conversation = await Conversation.create(
        druks_db, account_id=person.id, agent_id=agent_id, body="Find the facts"
    )
    message = await conversation.get_unanswered_message(druks_db)
    bridge = Bridge(None)
    since = Base.utc_now() - timedelta(days=7)
    if has_agent:
        run = await seed_note_run(druks_db, account_id=person.id)
        run.conversation_id = conversation.id
        (await seed_call(druks_db, run, "summarize")).cost_usd = 2.0
    for cost_before, amount in [(0.0, 0.2), (0.2, 0.7)]:
        assert await message.mark_delivered(druks_db)
        status = {
            "status": state,
            "messageId": message.id,
            "harness": "codex",
            "archivePath": "",
            "model": "openai/gpt-5-mini",
            "costBefore": cost_before,
            "error": "",
        }
        replies = [{"events": usage_events(message.id, [amount])}, {"events": []}]
        if state == "interrupted":
            bridge.request = AsyncMock(side_effect=[status, *replies])
            await service.follow_turn(druks_db, conversation, message, bridge)
        else:
            bridge.request = AsyncMock(side_effect=replies)
            await service.finish_turn(druks_db, conversation, message, bridge, status)
        if has_agent:
            assert await AgentCall.list_agent_costs(
                druks_db, [agent_id], kinds=[Summarize.kind], since=since
            ) == {agent_id: pytest.approx(2.0 + amount)}
        if amount == 0.2:
            message = await conversation.create_message(druks_db, "Continue")

    turns = list(await druks_db.scalars(select(Turn).order_by(Turn.id)))
    assert [turn.cost_usd for turn in turns] == pytest.approx([0.2, 0.5])
    assert all(
        (turn.conversation_id, turn.agent_id, turn.account_id, turn.model)
        == (conversation.id, agent_id, person.id, "openai/gpt-5-mini")
        for turn in turns
    )
    if has_agent:
        turns[0].created_at = since - timedelta(seconds=1)
        assert await AgentCall.list_agent_costs(druks_db, [agent_id], kinds=[], since=since) == {
            agent_id: pytest.approx(0.5)
        }


@pytest.mark.parametrize(
    ("harness", "model", "expected"),
    [
        ("codex", "openai/gpt-5.5", 0.046875),
        ("claude", "anthropic/claude-opus-4-7", 0.0),
    ],
    ids=["codex-tokens", "claude-stopped-before-output"],
)
async def test_turns_without_cost_updates_finish(druks_db, harness, model, expected):
    person = await Account.get_or_create(druks_db, "person@example.com")
    conversation = await Conversation.create(druks_db, account_id=person.id, body="Find the facts")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    bridge = Bridge(None)
    bridge.request = AsyncMock(side_effect=[{"events": []}])
    status = {
        "status": "replied" if harness == "codex" else "cancelled",
        "harness": harness,
        "model": model,
        "archivePath": "",
        "usageBefore": {
            "main.jsonl": {
                "model": "gpt-5.5",
                "tokens": {
                    "input_tokens": 10_000,
                    "cached_input_tokens": 5_000,
                    "output_tokens": 100,
                },
            },
        }
        if harness == "codex"
        else {},
        "usage": {
            "main.jsonl": {
                "model": "gpt-5.5",
                "tokens": {
                    "input_tokens": 70_500,
                    "cached_input_tokens": 35_000,
                    "output_tokens": 600,
                },
            },
        }
        if harness == "codex"
        else {},
    }

    await service.finish_turn(druks_db, conversation, message, bridge, status)

    turn = await druks_db.get(Turn, message.id)
    assert turn.cost_usd == pytest.approx(expected)
    assert turn.model == status["model"]
    assert message.state == status["status"]
