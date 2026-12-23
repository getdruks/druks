from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AliasPath, BeforeValidator, ConfigDict, Field

from druks.schemas import Schema


class UsageMetricSummary(Schema):
    percent_left: int | None = None
    resets_at: datetime | None = None
    # Set when this window meters one model separately from the rest,
    # naming it. None covers every model.
    model: str | None = None


class UsageProviderSummary(Schema):
    # A registered provider id (get_providers()) — the UI keys panels,
    # colors, and legends off it.
    id: str
    label: str
    # True when we have any usable percentage. False covers both "no
    # snapshot yet" (fresh install pre-first-poll) and "all parses
    # failed in the last snapshot".
    available: bool
    # False renders the connect action — the account holds no subscription
    # for this provider.
    connected: bool
    provider_email: str | None
    plan_tier: str | None = None
    five_hour: UsageMetricSummary | None = None
    weeks: list[UsageMetricSummary] = Field(default_factory=list)
    main_limit_reached: bool | None = None
    reserve: UsageMetricSummary | None = None
    # Unmetered plan (Codex business/enterprise). The window buckets are
    # synthesized permanently-full — the UI shows "unmetered" plus
    # actual consumption from druks' own run records instead of a
    # quota bar that never moves.
    unlimited: bool = False
    scraped_at: datetime | None = None
    # Seconds since the snapshot was persisted. None when ``available``
    # is False from "no row yet".
    age_seconds: int | None = None
    # True once a row is >24h old; the Usage page reports the scraper as stalled.
    stale: bool = False
    # Short tag from the snapshot: "auth_required" / "not_installed"
    # / "parse_failed" / "timeout" / "crashed". Drives the panel's
    # disclosure copy.
    error: str | None = None
    # Raw captured output — only included in the panel detail view so
    # the operator can debug a parse failure. Empty string when no
    # snapshot exists. Truncated server-side to the last 8KB.
    raw_output: str | None = None


class UsageResponse(Schema):
    # One summary per registered provider, in registry order.
    providers: list[UsageProviderSummary]


class UsageHistoryPoint(Schema):
    t: datetime
    pct: int


class UsageWindowHistory(Schema):
    model: str | None = None
    points: list[UsageHistoryPoint] = Field(default_factory=list)


class UsageProviderHistory(Schema):
    id: str
    # Percent-left samples, oldest first. ``five_hour`` covers the last
    # ~6h (one full 5h window plus headroom); ``weeks`` covers the last
    # 7 days as one downsampled series per weekly window. Either list is
    # empty when the provider never reported that window.
    five_hour: list[UsageHistoryPoint] = Field(default_factory=list)
    weeks: list[UsageWindowHistory] = Field(default_factory=list)
    reserve: list[UsageHistoryPoint] = Field(default_factory=list)


class UsageHistoryResponse(Schema):
    providers: list[UsageProviderHistory]


class UsageProviderToday(Schema):
    id: str
    # The viewer's own workflow runs, billed to their subscription.
    spend_usd: float
    # Runs and chat turns that anyone billed to the installation's API key.
    key_spend_usd: float = 0.0
    tokens: int
    runs: int
    # Spend per local hour (24 buckets) for the histogram.
    hours: list[float]
    # The viewer's own chat turns, billed to their subscription.
    chat_spend_usd: float
    chat_tokens: int
    chat_turns: int
    chat_hours: list[float]


class UsageTodayResponse(Schema):
    # Local day the aggregates cover — same boundary as the sys-strip's
    # spend-today figure (operator timezone, finished_at attribution).
    day: str
    timezone: str
    providers: list[UsageProviderToday]


# A cost in dollars, to four decimal places.
Usd = Annotated[Decimal, BeforeValidator(lambda cost: round(Decimal(str(cost)), 4))]


class UsageTokens(Schema):
    """Tokens by kind, read from the shape of ``normalize_token_usage``."""

    input: int = Field(validation_alias="input_tokens")
    cached_input: int = Field(validation_alias="cached_input_tokens")
    cache_creation: int = Field(validation_alias="cache_creation_tokens")
    output: int = Field(validation_alias="output_tokens")
    reasoning: int = Field(validation_alias="reasoning_tokens")


class UsageAgentCall(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    # None on a call from before Druks recorded its harness.
    harness: str | None
    model: str
    agent: str
    workflow: str = Field(validation_alias=AliasPath("run", "kind"))
    status: str = Field(validation_alias="live_status")
    started_at: datetime
    ended_at: datetime
    tokens: UsageTokens | None = Field(validation_alias="token_usage")
    cost_usd: Usd | None


class UsageTurn(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    harness: str | None
    model: str | None
    started_at: datetime
    ended_at: datetime
    tokens: UsageTokens | None
    cost_usd: Usd


class UsageBox(Schema):
    # The id that Drukbox gave the box, which the box's agent calls name.
    id: str
    machine: str
    provider: str
    instance_type: str | None
    cpu: int | None
    memory_gb: int | None
    has_run: bool
    started_at: datetime
    ended_at: datetime


class UsageInstallationResponse(Schema):
    # What ended in the window, without a prompt, a transcript, a run's name or its subject.
    calls: list[UsageAgentCall]
    turns: list[UsageTurn]
    boxes: list[UsageBox]
