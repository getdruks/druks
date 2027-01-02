from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def ensure_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown IANA timezone: {value!r}") from exc
    return value


def operator_local_day(timezone_name: str, now: datetime) -> tuple[ZoneInfo, datetime]:
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        timezone = ZoneInfo("UTC")
    local_start = now.astimezone(timezone).replace(hour=0, minute=0, second=0, microsecond=0)
    return timezone, local_start


def format_day(day: date, today: date) -> str:
    """``day`` in words, with its year when it is not the year of ``today``."""
    if day.year == today.year:
        return day.strftime("%a %-d %b")
    return day.strftime("%a %-d %b %Y")


def format_time(
    when: datetime, zone: ZoneInfo, day: date | None = None, *, inline: bool = False
) -> str:
    """``when`` in words, such as "Today, 14:30". Midnight shows only the day, and a time
    on ``day`` shows only the clock. ``inline`` gives the words inside a sentence."""
    local = when.astimezone(zone)
    clock = local.strftime("%H:%M")
    if day == local.date() and clock != "00:00":
        return clock
    today = datetime.now(zone).date()
    relative = {-1: "Yesterday", 0: "Today", 1: "Tomorrow"}.get((local.date() - today).days)
    label = relative or format_day(local.date(), today)
    if relative and inline:
        label = relative.lower()
    if clock == "00:00":
        return label
    return f"{label}, {clock}"
