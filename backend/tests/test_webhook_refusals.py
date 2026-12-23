import pytest
from conftest import connect_service
from druks.redis import get_client
from druks.services.telegram.webhooks import TelegramUpdates
from druks.webhooks.constants import DELIVERY_REFUSED_PREFIX, PROBE_HEADER

JIRA_URL = "/_external/jira/events/"


async def _connect_jira():
    await connect_service(
        "jira",
        identity={"base_url": "https://jira.test", "email": "a@b.com"},
        secrets={"api_key": "tok", "webhook_secret": "s3cret"},
    )


async def _get_refused_at(client, slug):
    cards = (await client.get("/api/services")).json()
    return next(card["webhookRefusedAt"] for card in cards if card["slug"] == slug)


# Jira raises the 401 itself, and Telegram returns False.
@pytest.mark.parametrize(
    ("slug", "url"), [("jira", JIRA_URL), ("telegram", f"/_external/{TelegramUpdates.path}")]
)
async def test_the_card_shows_a_refused_delivery(druks_client, druks_db, slug, url):
    await connect_service(slug, identity={}, secrets={"api_key": "tok", "webhook_secret": "s3cret"})
    assert not await _get_refused_at(druks_client, slug)
    assert (await druks_client.post(url, json={})).status_code == 401
    assert await _get_refused_at(druks_client, slug)
    assert 0 < await get_client().ttl(f"{DELIVERY_REFUSED_PREFIX}{slug}") <= 24 * 60 * 60


async def test_an_accepted_delivery_keeps_the_refusal(druks_client, druks_db):
    await _connect_jira()
    await druks_client.post(JIRA_URL, json={})
    # The 400 for the empty body comes after Druks accepts the secret.
    headers = {"x-druks-webhook-token": "s3cret", "x-jira-initiator": "u-1"}
    accepted = await druks_client.post(JIRA_URL, json={}, headers=headers)
    assert accepted.status_code == 400
    assert await _get_refused_at(druks_client, "jira")


async def test_a_disconnect_clears_the_refusal(druks_client, druks_db):
    await _connect_jira()
    await druks_client.post(JIRA_URL, json={})
    assert (await druks_client.delete("/api/services/jira")).status_code == 204
    assert not await _get_refused_at(druks_client, "jira")


async def test_a_service_with_no_card_records_no_refusal(druks_client, druks_db):
    assert (await druks_client.post(JIRA_URL, json={})).status_code == 401
    await _connect_jira()
    assert not await _get_refused_at(druks_client, "jira")


async def test_the_probe_of_the_doctor_records_no_refusal(druks_client, druks_db):
    await _connect_jira()
    refused = await druks_client.post(JIRA_URL, json={}, headers={PROBE_HEADER: "1"})
    assert refused.status_code == 401
    assert not await _get_refused_at(druks_client, "jira")
