from datetime import datetime
from decimal import Decimal

from sqlalchemy import Numeric, Row, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, load_only, raiseload

from druks.chat.enums import MessageState
from druks.chat.models import Message
from druks.durable.models import AgentCall, Run
from druks.harnesses.artifacts import normalize_token_usage
from druks.sandbox.models import SandboxBox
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


async def list_ended_calls(
    session: AsyncSession, *, since: datetime, until: datetime
) -> list[tuple[AgentCall, Decimal | None]]:
    """Each agent call of the installation that ended at or after ``since`` and before
    ``until``, with its cost rounded to 4 places. Only the columns that the route reads load,
    and of the run only its kind, its state and its last update: no account and no secret."""
    result = await session.execute(
        select(AgentCall, func.round(AgentCall.cost_usd.cast(Numeric), 4))
        .join(AgentCall.run)
        .options(
            load_only(
                AgentCall.harness,
                AgentCall.model,
                AgentCall.agent,
                AgentCall.status,
                AgentCall.started_at,
                AgentCall.finished_at,
                AgentCall.cost_metadata,
                raiseload=True,
            ),
            raiseload(AgentCall.subscription),
            raiseload(AgentCall.api_key),
            contains_eager(AgentCall.run)
            .load_only(Run.kind, Run.state, Run.updated_at, raiseload=True)
            .raiseload("*"),
        )
        # A coarse bound: a call with no finish has ended only once its run has, as ended_at
        # decides.
        .where(
            or_(
                and_(AgentCall.finished_at >= since, AgentCall.finished_at < until),
                and_(
                    AgentCall.finished_at.is_(None),
                    Run.updated_at >= since,
                    Run.updated_at < until,
                ),
            )
        )
        .order_by(AgentCall.id)
    )
    return [(call, cost_usd) for call, cost_usd in result.all() if call.ended_at]


async def list_ended_turns(session: AsyncSession, *, since: datetime, until: datetime) -> list[Row]:
    """Each chat turn of the installation that ended at or after ``since`` and before
    ``until``, with its cost rounded to 4 places. The message that a turn answered keeps the
    turn."""
    result = await session.execute(
        select(
            Message.id,
            Message.harness,
            Message.model,
            Message.delivered_at.label("started_at"),
            Message.turn_finished_at.label("ended_at"),
            Message.token_usage.label("tokens"),
            Message.token_count,
            func.round(Message.cost_usd.cast(Numeric), 4).label("cost_usd"),
        )
        .where(Message.turn_finished_at >= since, Message.turn_finished_at < until)
        .order_by(Message.id)
    )
    return list(result.all())


async def list_ended_boxes(session: AsyncSession, *, since: datetime, until: datetime) -> list[Row]:
    """Each sandbox box that ended at or after ``since`` and before ``until``. A box ends
    when Druks releases it, or else at its expiry, so ``until`` must not be in the future."""
    ended_at = func.coalesce(SandboxBox.ended_at, SandboxBox.expires_at)
    result = await session.execute(
        select(
            SandboxBox.host_id.label("id"),
            SandboxBox.machine,
            SandboxBox.provider,
            SandboxBox.instance_type,
            SandboxBox.cpu,
            SandboxBox.memory_gb,
            SandboxBox.run_id.is_not(None).label("has_run"),
            SandboxBox.started_at,
            ended_at.label("ended_at"),
        )
        .where(ended_at >= since, ended_at < until)
        .order_by(SandboxBox.id)
    )
    return list(result.all())
