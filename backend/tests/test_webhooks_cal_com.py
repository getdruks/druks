import hashlib
import hmac
import json
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import connect_service
from druks.registry import service_registry
from druks.testing import make_settings
from fastapi import HTTPException

SECRET = "whsec-cal-com"
BOOKING = {
    "uid": "bFJeNb2uX8ANpT3JL5EfXw",
    "bookingId": 91,
    "eventTypeId": 42,
    "title": "Intro call between Bo Silva and Ana Lima",
    "startTime": "2027-03-29T08:00:00Z",
    "endTime": "2027-03-29T08:30:00Z",
    "organizer": {"id": 7, "name": "Bo Silva", "email": "bo@example.com", "timeZone": "UTC"},
    "attendees": [
        {"name": "Ana Lima", "email": "ana@example.com", "timeZone": "America/Sao_Paulo"},
    ],
    "status": "ACCEPTED",
}
CREATED = {
    "triggerEvent": "BOOKING_CREATED",
    "createdAt": "2027-03-26T10:00:00.000Z",
    "payload": BOOKING,
}
FACTS = {
    "booking_uid": "bFJeNb2uX8ANpT3JL5EfXw",
    "event_type_id": 42,
    "starts_at": datetime(2027, 3, 29, 8, tzinfo=UTC),
    "ends_at": datetime(2027, 3, 29, 8, 30, tzinfo=UTC),
    "organizer_email": "bo@example.com",
    "attendee_emails": ["ana@example.com"],
}


def sign(body: bytes, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def webhooks(declared_services):
    # No app of the suite uses Cal.com, so only these tests declare it.
    service_registry.register(import_module("druks.services.cal_com").CalCom)
    return import_module("druks.services.cal_com.webhooks")


@pytest.fixture
async def card(webhooks, druks_db):
    await connect_service(
        "cal_com",
        identity={"username": "bo"},
        secrets={"api_key": "cal_live_secret-key", "webhook_secret": SECRET},
    )


def delivery(webhooks, tmp_path, payload: dict, *, signature: str = ""):
    """One delivery of Cal.com: ``payload``, with ``signature`` or else the signature of the
    webhook secret."""
    body = json.dumps(payload).encode()
    events = webhooks.CalComEvents(
        request=SimpleNamespace(
            headers={"x-cal-signature-256": signature or sign(body)},
            body=AsyncMock(return_value=body),
        ),
        kwargs={},
        settings=make_settings(tmp_path),
    )
    events.raw_body = body
    return events


@pytest.mark.parametrize(
    "signature",
    # Cal.com sends no-secret-provided for a webhook with no secret.
    [sign(json.dumps(CREATED).encode(), "another-secret"), "no-secret-provided"],
    ids=["another secret", "no secret at cal.com"],
)
async def test_a_delivery_without_the_signature_of_the_webhook_secret_is_refused(
    webhooks, tmp_path, card, signature
):
    events = delivery(webhooks, tmp_path, CREATED, signature=signature)

    with pytest.raises(HTTPException) as refused:
        await events.request_is_authentic()

    assert refused.value.status_code == 401


async def test_a_delivery_that_comes_again_publishes_its_booking_once(
    webhooks, tmp_path, card, druks_db, monkeypatch
):
    published = []

    async def emit(_session, event_type, **kwargs):
        published.append(event_type)

    monkeypatch.setattr("druks.signals.publish", emit)

    first = await delivery(webhooks, tmp_path, CREATED).respond(druks_db)
    again = await delivery(webhooks, tmp_path, CREATED).respond(druks_db)

    assert json.loads(first.body) == {"accepted": True}
    assert json.loads(again.body) == {"accepted": False, "duplicate": True}
    assert published == ["cal_com.booking_created"]


@pytest.mark.parametrize(
    ("trigger", "booking", "name", "facts"),
    [
        ("BOOKING_CREATED", BOOKING, "cal_com.booking_created", FACTS),
        (
            "BOOKING_RESCHEDULED",
            {
                **BOOKING,
                "uid": "kT7Ln4qR2sV9wX1yZ3aB5c",
                "startTime": "2027-03-29T08:30:00+00:00",
                "endTime": "2027-03-29T09:00:00+00:00",
                "rescheduleUid": "bFJeNb2uX8ANpT3JL5EfXw",
            },
            "cal_com.booking_rescheduled",
            {
                **FACTS,
                "booking_uid": "kT7Ln4qR2sV9wX1yZ3aB5c",
                "starts_at": datetime(2027, 3, 29, 8, 30, tzinfo=UTC),
                "ends_at": datetime(2027, 3, 29, 9, tzinfo=UTC),
                "previous_booking_uid": "bFJeNb2uX8ANpT3JL5EfXw",
            },
        ),
        (
            "BOOKING_CANCELLED",
            {**BOOKING, "cancellationReason": "Ana found another time."},
            "cal_com.booking_cancelled",
            {**FACTS, "cancellation_reason": "Ana found another time."},
        ),
        (
            "BOOKING_CANCELLED",
            BOOKING,
            "cal_com.booking_cancelled",
            {**FACTS, "cancellation_reason": None},
        ),
    ],
    ids=["created", "rescheduled", "cancelled", "cancelled with no reason"],
)
async def test_a_delivery_publishes_the_event_of_its_booking(
    webhooks, tmp_path, monkeypatch, trigger, booking, name, facts
):
    published = []

    async def emit(_session, event_type, **kwargs):
        published.append((event_type, kwargs))

    monkeypatch.setattr("druks.signals.publish", emit)
    payload = {"triggerEvent": trigger, "createdAt": "2027-03-26T10:00:00.000Z", "payload": booking}
    events = delivery(webhooks, tmp_path, payload)

    await getattr(events, f"on_{events.get_action()}")()

    assert published == [(name, facts)]
