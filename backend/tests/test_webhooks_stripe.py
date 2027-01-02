import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import connect_service
from druks.services.stripe.webhooks import StripeEvents
from druks.testing import make_settings
from fastapi import HTTPException

PAYMENT = {
    "id": "pi_1",
    "amount": 2000,
    "currency": "usd",
    "customer": "cus_1",
    "last_payment_error": {"code": "card_declined", "decline_code": "lost_card", "message": "No."},
}
PAYMENT_FACTS = {"payment_id": "pi_1", "amount": 2000, "currency": "usd", "customer_id": "cus_1"}
DISPUTE = {
    "id": "dp_1",
    "charge": "ch_1",
    "payment_intent": "pi_1",
    "amount": 2000,
    "currency": "usd",
    "reason": "fraudulent",
    "status": "needs_response",
    "evidence_details": {"due_by": 1767225600},
}
DISPUTE_FACTS = {
    "dispute_id": "dp_1",
    "charge_id": "ch_1",
    "payment_id": "pi_1",
    "amount": 2000,
    "currency": "usd",
    "reason": "fraudulent",
    "status": "needs_response",
}


def _delivery(tmp_path, *, event_type, stripe_object, secret="whsec_1", age=0):
    """One delivery of Stripe, signed with ``secret`` ``age`` seconds ago."""
    payload = {
        "id": "evt_1",
        "type": event_type,
        "livemode": True,
        "data": {"object": stripe_object},
    }
    body = json.dumps(payload).encode()
    signed_at = int(time.time()) - age
    signature = hmac.new(
        secret.encode(), f"{signed_at}.".encode() + body, hashlib.sha256
    ).hexdigest()
    events = StripeEvents(
        request=SimpleNamespace(headers={"stripe-signature": f"t={signed_at},v1={signature}"}),
        kwargs={},
        settings=make_settings(tmp_path),
    )
    events.raw_body = body
    return events


@pytest.mark.parametrize(
    ("secret", "age", "is_authentic"),
    [("whsec_1", 0, True), ("whsec_2", 0, False), ("whsec_1", 600, False)],
)
async def test_a_delivery_is_authentic_only_with_a_new_signature_of_the_endpoint(
    tmp_path, druks_db, secret, age, is_authentic
):
    await connect_service(
        "stripe", identity={}, secrets={"secret_key": "sk_test", "webhook_secret": "whsec_1"}
    )
    events = _delivery(
        tmp_path,
        event_type="payment_intent.succeeded",
        stripe_object=PAYMENT,
        secret=secret,
        age=age,
    )

    assert await events.request_is_authentic() is is_authentic


async def test_a_card_with_no_signing_secret_refuses_each_delivery(tmp_path, druks_db):
    await connect_service("stripe", identity={}, secrets={"secret_key": "sk_test"})
    events = _delivery(tmp_path, event_type="payment_intent.succeeded", stripe_object=PAYMENT)

    with pytest.raises(HTTPException) as refused:
        await events.request_is_authentic()

    assert refused.value.status_code == 401
    assert "no webhook signing secret" in refused.value.detail


@pytest.mark.parametrize(
    ("event_type", "stripe_object", "name", "facts"),
    [
        ("payment_intent.succeeded", PAYMENT, "stripe.payment_succeeded", PAYMENT_FACTS),
        (
            "payment_intent.payment_failed",
            PAYMENT,
            "stripe.payment_failed",
            {**PAYMENT_FACTS, "failure_code": "lost_card", "failure_message": "No."},
        ),
        (
            "charge.dispute.created",
            DISPUTE,
            "stripe.dispute_created",
            {**DISPUTE_FACTS, "evidence_due_at": datetime(2026, 1, 1, tzinfo=UTC)},
        ),
        ("charge.dispute.closed", DISPUTE, "stripe.dispute_closed", DISPUTE_FACTS),
    ],
)
async def test_a_delivery_publishes_the_event_of_its_payment_or_its_dispute(
    tmp_path, monkeypatch, event_type, stripe_object, name, facts
):
    published = []

    async def _emit(_session, event_type, **kwargs):
        published.append((event_type, kwargs))

    monkeypatch.setattr("druks.signals.publish", _emit)
    events = _delivery(tmp_path, event_type=event_type, stripe_object=stripe_object)

    await getattr(events, f"on_{events.get_action()}")()

    assert published == [(name, {"event_id": "evt_1", "is_live": True, **facts})]
