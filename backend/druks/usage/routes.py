from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.dependencies import current_account, current_admin_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.core.utils.time import operator_local_day
from druks.durable.enums import AgentCallStatus
from druks.harnesses.directory import list_providers
from druks.harnesses.providers import Provider, get_providers
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.usage.models import UsageScrape
from druks.usage.reads import (
    list_ended_boxes,
    list_ended_calls,
    list_ended_turns,
    list_finished_calls,
    list_finished_turns,
)
from druks.usage.schemas import (
    UsageAgentCall,
    UsageHistoryPoint,
    UsageHistoryResponse,
    UsageInstanceResponse,
    UsageMetricSummary,
    UsageProviderHistory,
    UsageProviderSummary,
    UsageProviderToday,
    UsageResponse,
    UsageTodayResponse,
    UsageWindowHistory,
)
from druks.usage.trends import FIVE_HOUR_RANGE, WEEK_RANGE, downsample

router = APIRouter()

# The /today bucket for calls whose model names no registered provider.
UNATTRIBUTED = "unattributed"

# An open tab must not hammer the providers.
_REFRESH_FLOOR_SECONDS = 60

# When a snapshot crosses this age the Usage page reports the scraper as
# stalled. 24h is "actually broken" given the default 5-minute poll cadence.
_STALE_AFTER_SECONDS = 24 * 60 * 60

# The dashboard sparklines keep this many points regardless of poll cadence.
_MAX_SPARK_POINTS = 72


@router.get(
    "",
    response_model=UsageResponse,
    response_model_by_alias=True,
)
async def get_usage(
    session: SessionDep, account: Account = Depends(current_account)
) -> UsageResponse:
    now = datetime.now(UTC)
    summaries = []
    for provider in get_providers():
        subscription = await VaultSecret.lookup(
            session, SecretKind.SUBSCRIPTION, Audience.provider(provider.id), account.id
        )
        summaries.append(
            _summarize(
                await UsageScrape.latest_for(session, provider.id, account.id),
                provider=provider,
                now=now,
                connected=bool(subscription),
                provider_email=subscription.identity["email"] if subscription else None,
            )
        )
    return UsageResponse(providers=summaries)


@router.post("/refresh")
async def refresh_usage(session: SessionDep, account: Account = Depends(current_account)) -> None:
    now = datetime.now(UTC)
    for provider in get_providers():
        subscription = await VaultSecret.lookup(
            session, SecretKind.SUBSCRIPTION, Audience.provider(provider.id), account.id
        )
        row = await UsageScrape.latest_for(session, provider.id, account.id)
        age = _age_seconds(row.scraped_at, now=now) if row else None
        if (
            subscription
            and provider.has_usage(subscription)
            and (age is None or age >= _REFRESH_FLOOR_SECONDS)
        ):
            await provider.poll_usage(session, subscription)


@router.get(
    "/history",
    response_model=UsageHistoryResponse,
    response_model_by_alias=True,
)
async def get_usage_history(
    session: SessionDep, account: Account = Depends(current_account)
) -> UsageHistoryResponse:
    now = datetime.now(UTC)
    return UsageHistoryResponse(
        providers=[
            await _provider_history(session, provider.id, account.id, now=now)
            for provider in get_providers()
        ],
    )


@router.get(
    "/today",
    response_model=UsageTodayResponse,
    response_model_by_alias=True,
)
async def get_usage_today(
    session: SessionDep, account: Account = Depends(current_account)
) -> UsageTodayResponse:
    # Deriving the operator-local-day window here (the query just takes it) keeps
    # this total identical to the sys-strip's and the agent surface's figures.
    timezone, local_start = operator_local_day(get_settings().timezone, datetime.now(UTC))
    until = local_start + timedelta(days=1)
    timezone_name = str(timezone)

    # Every call and turn counts, even one whose model names no provider (a pre-namespace
    # id): money spent must not vanish from the display.
    # Unclaimed ones land in an extra "unattributed" entry — the panel's
    # per-provider cards look up by id and skip it, its grand total sums the
    # whole list.
    ids = [provider.id for provider in get_providers()]
    names = [*ids, UNATTRIBUTED]

    def empty() -> dict:
        return {"spend": 0.0, "tokens": 0, "count": 0, "hours": [0.0] * 24}

    runs = {name: empty() for name in names}
    chat = {name: empty() for name in names}

    def add(bucket: dict, cost_usd: float | None, tokens: int, at: datetime) -> None:
        bucket["count"] += 1
        bucket["tokens"] += tokens
        if cost_usd is not None:
            bucket["spend"] += cost_usd
            bucket["hours"][at.astimezone(timezone).hour] += cost_usd

    for totals, rows in (
        (runs, await list_finished_calls(session, account.id, since=local_start, until=until)),
        (chat, await list_finished_turns(session, account.id, since=local_start, until=until)),
    ):
        for model, cost_usd, tokens, at in rows:
            provider = model.partition("/")[0]
            add(totals[provider if provider in totals else UNATTRIBUTED], cost_usd, tokens, at)

    # A call or a turn billed to the API key is charged to the installation. A provider that
    # an admin added by key runs on that key only, so its row holds what anyone billed to it.
    key_spend = dict.fromkeys(ids, 0.0)
    directory = {provider["provider"] for provider in list_providers()}
    added = []
    for totals, rows in (
        (runs, await list_finished_calls(session, None, since=local_start, until=until)),
        (chat, await list_finished_turns(session, None, since=local_start, until=until)),
    ):
        for model, cost_usd, tokens, at in rows:
            provider = model.partition("/")[0]
            if provider in directory:
                if provider not in key_spend:
                    added.append(provider)
                    key_spend[provider] = 0.0
                    runs[provider], chat[provider] = empty(), empty()
                add(totals[provider], cost_usd, tokens, at)
            if provider in key_spend and cost_usd is not None:
                key_spend[provider] += cost_usd

    ids += sorted(added)
    names = [*ids, UNATTRIBUTED]
    has_unattributed = runs[UNATTRIBUTED]["count"] or chat[UNATTRIBUTED]["count"]
    return UsageTodayResponse(
        day=local_start.date().isoformat(),
        timezone=timezone_name,
        providers=[
            UsageProviderToday(
                id=name,
                spend_usd=round(runs[name]["spend"], 4),
                key_spend_usd=round(key_spend.get(name, 0.0), 4),
                tokens=runs[name]["tokens"],
                runs=runs[name]["count"],
                hours=[round(v, 4) for v in runs[name]["hours"]],
                chat_spend_usd=round(chat[name]["spend"], 4),
                chat_tokens=chat[name]["tokens"],
                chat_turns=chat[name]["count"],
                chat_hours=[round(v, 4) for v in chat[name]["hours"]],
            )
            for name in (names if has_unattributed else ids)
        ],
    )


@router.get(
    "/instance",
    response_model=UsageInstanceResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def get_usage_instance(
    session: SessionDep, since: AwareDatetime, until: AwareDatetime | None = None
) -> UsageInstanceResponse:
    """The agent calls, chat turns and sandbox boxes of the whole installation that ended
    at or after ``since`` and before ``until``. A missing or future ``until`` reads as now."""
    now = datetime.now(UTC)
    until = min(until or now, now)
    return UsageInstanceResponse(
        calls=[
            UsageAgentCall(
                id=call.id,
                harness=call.harness,
                model=call.model,
                agent=call.agent,
                workflow=call.run.kind,
                status=call.live_status,
                is_abandoned=call.live_status == AgentCallStatus.ABANDONED,
                started_at=call.started_at,
                ended_at=call.ended_at,
                tokens=call.token_usage,
                cost_usd=cost_usd,
            )
            for call, cost_usd in await list_ended_calls(session, since=since, until=until)
        ],
        turns=await list_ended_turns(session, since=since, until=until),
        boxes=await list_ended_boxes(session, since=since, until=until),
    )


async def _provider_history(
    session: AsyncSession, provider_id: str, account_id: str, *, now: datetime
) -> UsageProviderHistory:
    rows = await UsageScrape.history_for(session, provider_id, account_id, since=now - WEEK_RANGE)
    five_hour_cutoff = now - FIVE_HOUR_RANGE
    five_hour = [
        UsageHistoryPoint(t=row.scraped_at, pct=row.five_hour_percent_left)
        for row in rows
        if row.five_hour_percent_left is not None and row.scraped_at >= five_hour_cutoff
    ]
    weekly_points: dict[str | None, list[UsageHistoryPoint]] = {}
    for row in rows:
        for week in row.capacity_weeks:
            if week["percent_left"] is not None:
                weekly_points.setdefault(week["model"], []).append(
                    UsageHistoryPoint(t=row.scraped_at, pct=week["percent_left"])
                )
    return UsageProviderHistory(
        id=provider_id,
        five_hour=downsample(five_hour, cap=_MAX_SPARK_POINTS),
        reserve=downsample(
            [
                UsageHistoryPoint(t=row.scraped_at, pct=reserve["percent_left"])
                for row in rows
                if (reserve := row.reserve) and reserve["percent_left"] is not None
            ],
            cap=_MAX_SPARK_POINTS,
        ),
        weeks=[
            UsageWindowHistory(
                model=model,
                points=downsample(points, cap=_MAX_SPARK_POINTS),
            )
            for model, points in weekly_points.items()
        ],
    )


def _summarize(
    row: UsageScrape | None,
    *,
    provider: Provider,
    now: datetime,
    connected: bool,
    provider_email: str | None,
) -> UsageProviderSummary:
    if not row:
        return UsageProviderSummary(
            id=provider.id,
            label=provider.label,
            available=False,
            connected=connected,
            provider_email=provider_email,
        )
    age = _age_seconds(row.scraped_at, now=now)
    five_hour = None
    if row.five_hour_percent_left is not None or row.five_hour_resets_at:
        five_hour = UsageMetricSummary(
            percent_left=row.five_hour_percent_left,
            resets_at=row.five_hour_resets_at,
        )
    return UsageProviderSummary(
        id=provider.id,
        label=provider.label,
        available=row.parse_ok,
        connected=connected,
        provider_email=provider_email,
        plan_tier=row.plan_tier,
        five_hour=five_hour,
        weeks=[UsageMetricSummary.model_validate(week) for week in row.capacity_weeks],
        main_limit_reached=row.main_limit_reached,
        reserve=UsageMetricSummary.model_validate(row.reserve) if row.reserve else None,
        unlimited=row.unlimited,
        scraped_at=row.scraped_at,
        age_seconds=age,
        stale=age is not None and age >= _STALE_AFTER_SECONDS,
        error=row.error,
        raw_output=row.raw_output,
    )


def _age_seconds(scraped_at: datetime | None, *, now: datetime) -> int | None:
    if not scraped_at:
        return
    return max(0, int((now - scraped_at).total_seconds()))
