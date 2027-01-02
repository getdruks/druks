from datetime import UTC, datetime

from druks.redis import get_client

from .constants import DELIVERY_REFUSED_PREFIX

_REFUSAL_TTL_SECONDS = 24 * 60 * 60


async def mark_refusal(slug: str) -> None:
    # An accepted delivery does not clear it: another sender can still have the old secret.
    await get_client().set(
        f"{DELIVERY_REFUSED_PREFIX}{slug}", datetime.now(UTC).isoformat(), ex=_REFUSAL_TTL_SECONDS
    )


async def clear_refusal(slug: str) -> None:
    await get_client().delete(f"{DELIVERY_REFUSED_PREFIX}{slug}")


async def get_refused_at(slug: str) -> datetime | None:
    """When Druks last refused a delivery of the service, in the last 24 hours."""
    if refused_at := await get_client().get(f"{DELIVERY_REFUSED_PREFIX}{slug}"):
        return datetime.fromisoformat(refused_at.decode())
    return
