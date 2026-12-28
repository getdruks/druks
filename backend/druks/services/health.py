import json
from datetime import UTC, datetime

from druks.redis import get_client
from druks.secrets.models import VaultSecret
from druks.webhooks.constants import DELIVERY_REFUSED_PREFIX

from .constants import STOPPED_PREFIX


async def mark_stopped(slug: str, reason: str, fingerprint: str) -> None:
    """Record that the provider refuses the service's credential. ``fingerprint`` is the one
    of the card that the provider refused, and the mark says nothing about a later card. The
    mark stays until the provider accepts the credential again, or an admin changes or
    disconnects the service. It keeps the time of the first refusal of that card."""
    key = f"{STOPPED_PREFIX}{slug}"
    stopped_at = datetime.now(UTC).isoformat()
    previous = await get_client().get(key)
    if previous and (stop := json.loads(previous)).get("fingerprint") == fingerprint:
        stopped_at = stop["stopped_at"]
    stop = {"stopped_at": stopped_at, "stopped_reason": reason, "fingerprint": fingerprint}
    await get_client().set(key, json.dumps(stop))


async def clear_stop(slug: str) -> None:
    await get_client().delete(f"{STOPPED_PREFIX}{slug}")


async def list_warnings(cards: dict[str, VaultSecret | None]) -> dict[str, dict]:
    """What Settings → Connections warns of for each service of ``cards``, which gives the
    card of each one: the stop that ``mark_stopped`` recorded for that card, and when Druks
    last refused a webhook delivery of the service."""
    keys = [prefix + slug for slug in cards for prefix in (STOPPED_PREFIX, DELIVERY_REFUSED_PREFIX)]
    values = await get_client().mget(keys) if keys else []
    stored = dict(zip(keys, values, strict=True))
    warnings = {}
    for slug, card in cards.items():
        warnings[slug] = {"webhook_refused_at": stored[DELIVERY_REFUSED_PREFIX + slug]}
        stop = json.loads(stored[STOPPED_PREFIX + slug] or "{}")
        if card and stop.get("fingerprint") == card.get_fingerprint():
            warnings[slug] |= {
                "stopped_at": stop["stopped_at"],
                "stopped_reason": stop["stopped_reason"],
            }
    return warnings
