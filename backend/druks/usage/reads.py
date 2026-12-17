from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.chat.enums import MessageState
from druks.chat.models import Message
from druks.durable.models import AgentCall
from druks.harnesses.artifacts import normalize_token_usage
from druks.secrets.models import VaultSecret


async def list_finished_calls(
    session: AsyncSession, account_id: str | None, *, since: datetime, until: datetime
) -> list[tuple[str, float | None, int, datetime]]:
    """Each workflow call that finished in the window: its model, cost, tokens and finish.
    No account means the calls on an API key."""
    result = await session.execute(
        select(
            AgentCall.model,
            AgentCall.cost_usd,
            AgentCall.cost_metadata,
            AgentCall.finished_at,
        )
        .outerjoin(VaultSecret, AgentCall.subscription_id == VaultSecret.id)
        .where(VaultSecret.account_id == account_id)
        .where(AgentCall.finished_at.is_not(None))
        .where(AgentCall.finished_at >= since)
        .where(AgentCall.finished_at < until)
    )
    calls = []
    for model, cost_usd, cost_metadata, finished_at in result.all():
        usage = normalize_token_usage(cost_metadata)
        calls.append((model, cost_usd, usage["total_tokens"] if usage else 0, finished_at))
    return calls


async def list_finished_turns(
    session: AsyncSession, account_id: str | None, *, since: datetime, until: datetime
) -> list[tuple[str, float, int, datetime]]:
    """Each chat turn that began in the window and has ended: its model, cost, tokens and
    start. No account means the turns on an API key."""
    result = await session.execute(
        select(Message.model, Message.cost_usd, Message.token_count, Message.delivered_at)
        .outerjoin(VaultSecret, Message.subscription_id == VaultSecret.id)
        .where(VaultSecret.account_id == account_id)
        .where(Message.model.is_not(None))
        .where(Message.state != MessageState.DELIVERED)
        .where(Message.delivered_at >= since)
        .where(Message.delivered_at < until)
    )
    return [tuple(row) for row in result.all()]
