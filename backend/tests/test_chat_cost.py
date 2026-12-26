from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import connect_anthropic_subscription, seed_note_run
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.bridge import Bridge
from druks.chat.enums import MessageRole
from druks.chat.models import Conversation, Message
from druks.harnesses.codex import CodexHarness
from druks.harnesses.models import ProviderCatalog
from druks.models import Base
from druks.testing import seed_call
from druks_field_notes.workflows import Summarize
from sqlalchemy import select


def test_codex_prices_and_counts_each_sessions_growth():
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
    prices = {
        "gpt-5.5": {"input": 1.25, "output": 10.0, "cache_read": 0.125},
        "gpt-5-mini": {"input": 0.25, "output": 2.0, "cache_read": 0.025},
    }
    cost, tokens = CodexHarness.get_token_usage(usage, before=previous, prices=prices)
    assert cost == pytest.approx(0.455)
    assert tokens == {
        "input_tokens": 1_200_000,
        "output_tokens": 100_000,
        "cached_input_tokens": 200_000,
        "cache_creation_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 1_300_000,
    }
    assert CodexHarness.get_token_usage(usage, before=usage, prices=prices) == (0.0, None)


def test_codex_counts_no_negative_growth_of_a_session():
    previous = {"main.jsonl": {"model": "gpt-5.5", "tokens": {"input_tokens": 30_000}}}
    usage = {
        "main.jsonl": {"model": "gpt-5.5", "tokens": {"input_tokens": 20_000, "output_tokens": 300}}
    }
    prices = {"gpt-5.5": {"input": 1.25, "output": 10.0}}

    cost, tokens = CodexHarness.get_token_usage(usage, before=previous, prices=prices)

    assert cost == pytest.approx(0.003)
    assert tokens == {
        "input_tokens": 0,
        "output_tokens": 300,
        "cached_input_tokens": 0,
        "cache_creation_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 300,
    }


@pytest.mark.parametrize("state", ["replied", "interrupted"])
async def test_turns_keep_their_cost_and_increase_the_agents_weekly_cost(druks_db, state):
    person = await Account.get_or_create(druks_db, "person@example.com")
    agent = Agent(
        name="Researcher",
        slug="researcher",
        description="Finds facts.",
        instructions="Find the facts.",
        skills=[],
        services=[],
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
            "cost": amount,
            "costBefore": cost_before,
            "usage": {},
            "error": "",
        }
        if state == "interrupted":
            bridge.request = AsyncMock(side_effect=[status, {"events": []}])
            await service.follow_turn(druks_db, conversation, message, bridge)
        else:
            bridge.request = AsyncMock(side_effect=[{"events": []}])
            await service.finish_turn(druks_db, conversation, message, bridge, status)
        assert await Agent.list_costs(druks_db, [agent], workflows=[Summarize], since=since) == {
            agent_id: pytest.approx(2.0 + amount)
        }
        if amount == 0.2:
            message = await conversation.create_message(druks_db, "Continue")

    prompts = list(
        await druks_db.scalars(
            select(Message).where(Message.role == MessageRole.USER).order_by(Message.id)
        )
    )
    assert [prompt.cost_usd for prompt in prompts] == pytest.approx([0.2, 0.5])
    prompts[0].created_at = since - timedelta(seconds=1)
    assert await Agent.list_costs(druks_db, [agent], workflows=[], since=since) == {
        agent_id: pytest.approx(0.5)
    }


@pytest.mark.parametrize(
    ("harness", "expected"),
    [
        ("codex", 0.046875),
        ("claude", 0.0),
    ],
    ids=["codex-tokens", "claude-stopped-before-output"],
)
async def test_turns_without_cost_updates_finish(druks_db, harness, expected):
    catalog = await ProviderCatalog.create(druks_db, "openai", [], label="OpenAI")
    catalog.prices = {"gpt-5.5": {"input": 1.25, "output": 10.0, "cache_read": 0.125}}
    person = await Account.get_or_create(druks_db, "person@example.com")
    conversation = await Conversation.create(druks_db, account_id=person.id, body="Find the facts")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    bridge = Bridge(None)
    bridge.request = AsyncMock(side_effect=[{"events": []}])
    status = {
        "status": "replied" if harness == "codex" else "cancelled",
        "harness": harness,
        "archivePath": "",
        "cost": 0,
        "costBefore": 0,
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

    assert message.cost_usd == pytest.approx(expected)
    assert message.state == status["status"]


@pytest.mark.parametrize(
    ("bridge_usage", "token_usage", "token_count"),
    [
        (
            {
                "promptUsage": {
                    "inputTokens": 500,
                    "cachedReadTokens": 30_000,
                    "cachedWriteTokens": 2_000,
                    "outputTokens": 200,
                    "thoughtTokens": 50,
                    "totalTokens": 32_750,
                }
            },
            {
                "input_tokens": 32_500,
                "output_tokens": 250,
                "cached_input_tokens": 30_000,
                "cache_creation_tokens": 2_000,
                "reasoning_tokens": 50,
                "total_tokens": 32_750,
            },
            32_750,
        ),
        (
            {
                "promptUsage": {
                    "inputTokens": 300,
                    "cachedReadTokens": 600,
                    "outputTokens": 100,
                    "thoughtTokens": 50,
                    "totalTokens": 1_000,
                }
            },
            {
                "input_tokens": 900,
                "output_tokens": 100,
                "cached_input_tokens": 600,
                "cache_creation_tokens": 0,
                "reasoning_tokens": 50,
                "total_tokens": 1_000,
            },
            1_000,
        ),
        ({"tokenCount": 1_100}, None, 1_100),
    ],
    ids=["adapter-output-without-reasoning", "adapter-output-with-reasoning", "older-bridge-total"],
)
async def test_a_finished_turn_keeps_its_tokens_its_harness_and_when_it_settled(
    druks_db, bridge_usage, token_usage, token_count
):
    person = await Account.get_or_create(druks_db, "person@example.com")
    conversation = await Conversation.create(druks_db, account_id=person.id, body="Find the facts")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    bridge = Bridge(None)
    bridge.request = AsyncMock(side_effect=[{"events": []}])
    status = {
        "status": "replied",
        "harness": "claude",
        "archivePath": "",
        "cost": 0.3,
        "costBefore": 0.1,
        "usage": {},
        **bridge_usage,
    }
    before = Base.utc_now()

    await service.finish_turn(druks_db, conversation, message, bridge, status)

    assert (message.token_usage, message.token_count) == (token_usage, token_count)
    assert message.harness == "claude"
    assert before <= message.turn_finished_at <= Base.utc_now()


async def test_a_turn_that_the_bridge_never_got_loses_its_model_harness_and_sign_in(druks_db):
    subscription = await connect_anthropic_subscription("person@example.com")
    person = await Account.get_or_create(druks_db, "person@example.com")
    conversation = await Conversation.create(druks_db, account_id=person.id, body="Find the facts")
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    message.model = "anthropic/claude-opus-4-7"
    message.subscription_id = subscription.id
    message.harness = "claude"
    bridge = Bridge(None)
    bridge.request = AsyncMock(side_effect=[{"status": "idle", "messageId": ""}])

    await service.follow_turn(druks_db, conversation, message, bridge)

    assert (message.state, message.model, message.harness, message.subscription_id) == (
        "pending",
        None,
        None,
        None,
    )
