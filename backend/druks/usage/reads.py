from datetime import datetime

from sqlalchemy import Row, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, load_only, raiseload

from druks.chat.enums import MessageState
from druks.chat.models import Message
from druks.durable.models import AgentCall, Run
from druks.harnesses.artifacts import normalize_token_usage
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import MACHINE_LABEL, RUN_LABEL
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


async def list_installation_calls(
    session: AsyncSession, *, since: datetime, until: datetime
) -> list[AgentCall]:
    """Each agent call of the installation that ended at or after ``since`` and before
    ``until``. It loads no account and no secret."""
    calls = await session.scalars(
        select(AgentCall)
        .join(AgentCall.run)
        .options(
            load_only(
                AgentCall.harness,
                AgentCall.model,
                AgentCall.agent,
                AgentCall.status,
                AgentCall.started_at,
                AgentCall.finished_at,
                AgentCall.cost_usd,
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
    return [call for call in calls if call.ended_at]


async def list_installation_turns(
    session: AsyncSession, *, since: datetime, until: datetime
) -> list[Row]:
    """Each chat turn of the installation that ended at or after ``since`` and before
    ``until``."""
    result = await session.execute(
        select(
            Message.id,
            Message.harness,
            Message.model,
            Message.delivered_at.label("started_at"),
            Message.turn_finished_at.label("ended_at"),
            Message.token_usage.label("tokens"),
            Message.cost_usd,
        )
        .where(Message.turn_finished_at >= since, Message.turn_finished_at < until)
        .order_by(Message.id)
    )
    return list(result.all())


async def list_installation_boxes(
    session: AsyncSession, *, since: datetime, until: datetime
) -> list[dict[str, object]]:
    """Each sandbox box of the installation that Drukbox deleted at or after ``since`` and
    before ``until``. A box has a run when the run that its label names still exists."""
    hosts = await sandbox_client.list_deleted_hosts(since=since, until=until)
    run_ids = set(
        await session.scalars(
            select(Run.id).where(Run.id.in_([host.labels[RUN_LABEL] for host in hosts]))
        )
    )
    return [
        {
            "id": host.id,
            "machine": host.labels[MACHINE_LABEL],
            "provider": host.provider,
            "instance_type": host.instance_type,
            "cpu": host.cpu,
            "memory_gb": host.memory_gb,
            "has_run": host.labels[RUN_LABEL] in run_ids,
            # A warm box counts from when Druks got it.
            "started_at": host.claimed_at or host.created_at,
            "ended_at": host.deleted_at,
        }
        for host in hosts
    ]
