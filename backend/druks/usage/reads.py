import datetime
from collections import Counter
from decimal import Decimal

from sqlalchemy import Row, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, load_only, raiseload

from druks.chat.enums import MessageState
from druks.chat.models import Message
from druks.durable.enums import AgentCallStatus
from druks.durable.models import AgentCall, Run
from druks.harnesses.artifacts import normalize_token_usage
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import MACHINE_LABEL
from druks.secrets.models import VaultSecret
from druks.usage.exceptions import UsageDaysError


async def list_finished_calls(
    session: AsyncSession,
    account_id: str | None,
    *,
    since: datetime.datetime,
    until: datetime.datetime,
) -> list[tuple[str, float | None, int, datetime.datetime]]:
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
    session: AsyncSession,
    account_id: str | None,
    *,
    since: datetime.datetime,
    until: datetime.datetime,
) -> list[tuple[str, float, int, datetime.datetime]]:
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
    session: AsyncSession, *, since: datetime.datetime, until: datetime.datetime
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
                AgentCall.status,
                AgentCall.finished_at,
                AgentCall.cost_usd,
                AgentCall.cost_metadata,
                raiseload=True,
            ),
            raiseload(AgentCall.subscription),
            raiseload(AgentCall.api_key),
            contains_eager(AgentCall.run)
            .load_only(Run.state, Run.updated_at, raiseload=True)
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
    )
    return [call for call in calls if call.ended_at]


async def list_installation_turns(
    session: AsyncSession, *, since: datetime.datetime, until: datetime.datetime
) -> list[Row]:
    """Each chat turn of the installation that ended at or after ``since`` and before
    ``until``."""
    result = await session.execute(
        select(
            Message.harness,
            Message.model,
            Message.turn_finished_at.label("ended_at"),
            Message.token_usage,
            Message.cost_usd,
        ).where(Message.turn_finished_at >= since, Message.turn_finished_at < until)
    )
    return list(result.all())


async def list_usage_days(
    session: AsyncSession, *, since: datetime.date, until: datetime.date | None = None
) -> list[dict]:
    """What the installation used on each UTC day from ``since`` through ``until``, never
    past today, which a missing ``until`` means. Each day is in the answer, one with no use
    too. Drukbox keeps a deleted box for its retention, 30 days by default, so an older day
    has no sandbox minutes. Raises ``DeletedHostsUnavailableError`` when Drukbox does not
    list the boxes, because an answer without them would read as days with none, and
    ``UsageDaysError`` when ``until`` comes before ``since``."""
    if until and until < since:
        raise UsageDaysError(f"The days end on {until}, before they start on {since}.")
    today = datetime.datetime.now(datetime.UTC).date()
    until = min(until or today, today)
    days = {
        since + datetime.timedelta(days=offset): {
            "sandbox_minutes": Counter(),
            "calls": {},
            "turns": {},
        }
        for offset in range((until - since).days + 1)
    }
    start = datetime.datetime.combine(since, datetime.time(), datetime.UTC)
    end = datetime.datetime.combine(
        until + datetime.timedelta(days=1), datetime.time(), datetime.UTC
    )
    for host in await sandbox_client.list_deleted_hosts(since=start, until=end):
        ended_at = datetime.datetime.fromisoformat(host.deleted_at)
        # A warm box counts from when Druks got it.
        started_at = datetime.datetime.fromisoformat(host.claimed_at or host.created_at)
        sandbox_minutes = days[ended_at.astimezone(datetime.UTC).date()]["sandbox_minutes"]
        sandbox_minutes[host.provider, host.labels[MACHINE_LABEL]] += (
            ended_at - started_at
        ).total_seconds() / 60
    for call in await list_installation_calls(session, since=start, until=end):
        entry = _add_to_entry(
            days[call.ended_at.astimezone(datetime.UTC).date()]["calls"],
            call.harness,
            call.model,
            call.token_usage,
            call.cost_usd,
        )
        entry.setdefault("abandoned", 0)
        entry.setdefault("cost_unknown", 0)
        if call.live_status == AgentCallStatus.ABANDONED:
            entry["abandoned"] += 1
        # ast-grep-ignore: truthiness -- A cost of 0 is known; None means Druks knows none.
        if call.cost_usd is None:
            entry["cost_unknown"] += 1
    for turn in await list_installation_turns(session, since=start, until=end):
        _add_to_entry(
            days[turn.ended_at.astimezone(datetime.UTC).date()]["turns"],
            turn.harness,
            turn.model,
            turn.token_usage,
            turn.cost_usd,
        )
    return [
        {
            "day": day,
            "sandbox_minutes": [
                {"provider": provider, "machine": machine, "minutes": minutes}
                for (provider, machine), minutes in sorted(usage["sandbox_minutes"].items())
            ],
            "calls": [entry for _, entry in sorted(usage["calls"].items())],
            "turns": [entry for _, entry in sorted(usage["turns"].items())],
        }
        for day, usage in days.items()
    ]


def _add_to_entry(
    entries: dict,
    harness: str | None,
    model: str | None,
    tokens: dict[str, int] | None,
    cost_usd: float | None,
) -> dict:
    """Add one call or turn to the entry of its harness and model, and return the entry."""
    entry = entries.setdefault(
        (harness or "", model or ""),
        {
            "harness": harness,
            "model": model,
            "count": 0,
            "cost_usd": Decimal(0),
            "tokens": {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "cache_creation_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
            },
        },
    )
    entry["count"] += 1
    if cost_usd:
        entry["cost_usd"] += Decimal(str(cost_usd))
    if tokens:
        for kind in entry["tokens"]:
            entry["tokens"][kind] += tokens[kind]
    return entry
