import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace

import pytest
from conftest import connect_service
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.testing import make_settings
from fastapi import HTTPException

API = "https://api.calendly.com"
SECRET = "webhook-signing-key"
SIGNED_AT = 1806314400
HOST_USER = f"{API}/users/AAAAAAAAAAAAAAAA"
INTRO = f"{API}/event_types/CCCCCCCCCCCCCCCC"
EVENT = f"{API}/scheduled_events/DDDDDDDDDDDDDDDD"
INVITEE = f"{EVENT}/invitees/FFFFFFFFFFFFFFFF"
SCHEDULED_EVENT = {
    "uri": EVENT,
    "name": "Intro call",
    "status": "active",
    "start_time": "2027-03-29T08:00:00.000000Z",
    "end_time": "2027-03-29T08:30:00.000000Z",
    "event_type": INTRO,
    "location": {"type": "google_conference", "status": "pushed"},
    "invitees_counter": {"total": 1, "active": 1, "limit": 1},
    "event_memberships": [{"user": HOST_USER, "user_email": "bo@example.com"}],
    "event_guests": [],
}
BOOKED = {
    "event": "invitee.created",
    "created_at": "2027-03-26T10:00:00.000000Z",
    "created_by": HOST_USER,
    "payload": {
        "uri": INVITEE,
        "email": "ana@example.com",
        "name": "Ana Lima",
        "status": "active",
        "timezone": "America/Sao_Paulo",
        "event": EVENT,
        "questions_and_answers": [],
        "rescheduled": False,
        "old_invitee": None,
        "new_invitee": None,
        "scheduled_event": SCHEDULED_EVENT,
    },
}
# Ana moves the meeting. Calendly cancels her invitee, and creates a new one.
MOVED = {
    **BOOKED,
    "event": "invitee.canceled",
    "created_at": "2027-03-27T09:00:00.000000Z",
    "payload": {
        **BOOKED["payload"],
        "status": "canceled",
        "rescheduled": True,
        "new_invitee": f"{API}/scheduled_events/GGGGGGGGGGGGGGGG/invitees/HHHHHHHHHHHHHHHH",
        "cancellation": {
            "canceled_by": "Ana Lima",
            "reason": None,
            "canceler_type": "invitee",
            "created_at": "2027-03-27T09:00:00.000000Z",
        },
    },
}
FACTS = {
    "invitee_uri": INVITEE,
    "event_uri": EVENT,
    "event_type_uri": INTRO,
    "email": "ana@example.com",
    "starts_at": datetime(2027, 3, 29, 8, tzinfo=UTC),
    "ends_at": datetime(2027, 3, 29, 8, 30, tzinfo=UTC),
}
BODY = json.dumps(BOOKED).encode()
# The digest of the body alone, without the time that Calendly signs with it.
UNTIMED = hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()
APP_FILE = """
apiVersion: druks/v1
kind: App
name: intro_calls
workflows:
  - name: read_booking
    runs:
      onEvent:
        calendly.invitee_created:
          when: >-
            {{ event.event_type_uri == 'https://api.calendly.com/event_types/CCCCCCCCCCCCCCCC' }}
    inputs:
      - {name: invitee_uri, type: text}
    steps:
      - name: read
        run: |
          invitee_uri=$(jq -r .workflow.invitee_uri)
          curl -s "$invitee_uri" -H "Authorization: Bearer $CALENDLY_API_KEY" >&2
        secrets: [calendly.api_key]
"""


def sign(body: bytes, signed_at: int, secret: str = SECRET) -> str:
    """The Calendly-Webhook-Signature of ``body``, signed at ``signed_at`` with ``secret``."""
    digest = hmac.new(secret.encode(), f"{signed_at}.".encode() + body, hashlib.sha256)
    return f"t={signed_at},v1={digest.hexdigest()}"


@pytest.fixture
def webhooks(declared_services):
    # No app of the suite uses Calendly, so only these tests declare it.
    service_registry.register(import_module("druks.services.calendly").Calendly)
    return import_module("druks.services.calendly.webhooks")


@pytest.fixture
async def card(webhooks, druks_db):
    await connect_service(
        "calendly",
        identity={"email": "bo@example.com"},
        secrets={"api_key": "secret-calendly-token", "webhook_secret": SECRET},
    )


@pytest.fixture
def published(monkeypatch):
    """The name and the fields of each event that Druks publishes."""
    events = []

    async def publish(_session, name, **fields):
        events.append((name, fields))

    monkeypatch.setattr("druks.signals.publish", publish)
    return events


def deliver(webhooks, tmp_path, body: bytes, headers: dict):
    """One delivery of Calendly, with ``body`` and ``headers``."""
    events = webhooks.CalendlyEvents(
        request=SimpleNamespace(headers=headers), kwargs={}, settings=make_settings(tmp_path)
    )
    events.raw_body = body
    return events


@pytest.mark.parametrize(
    "headers",
    [
        {"calendly-webhook-signature": sign(BODY, SIGNED_AT, "another-key")},
        {"calendly-webhook-signature": f"t={SIGNED_AT},v1={UNTIMED}"},
        {},
    ],
    ids=["another key", "body without its time", "no signature"],
)
async def test_a_delivery_that_the_signing_key_did_not_sign_is_refused(
    webhooks, card, tmp_path, headers
):
    events = deliver(webhooks, tmp_path, BODY, headers)

    with pytest.raises(HTTPException) as refused:
        await events.request_is_authentic()

    assert refused.value.status_code == 401


@pytest.mark.parametrize(
    ("age", "is_authentic"),
    [(0, True), (181, False), (-181, False)],
    ids=["new", "old", "from the future"],
)
async def test_a_signed_delivery_is_authentic_only_within_three_minutes_of_its_time(
    webhooks, card, tmp_path, monkeypatch, age, is_authentic
):
    monkeypatch.setattr(time, "time", lambda: SIGNED_AT + age)
    signature = {"calendly-webhook-signature": sign(BODY, SIGNED_AT)}
    events = deliver(webhooks, tmp_path, BODY, signature)

    assert await events.request_is_authentic() is is_authentic


async def test_calendly_delivering_an_invitee_again_publishes_it_one_time(
    card, druks_client, published
):
    answers = []
    for payload in (BOOKED, BOOKED, MOVED):
        # Druks checks the signature of the bytes that Calendly sent, whatever their spacing.
        body = json.dumps(payload, indent=2).encode()
        headers = {"Calendly-Webhook-Signature": sign(body, int(time.time()))}
        answer = await druks_client.post(
            "/_external/calendly/events/", content=body, headers=headers
        )
        answers.append(answer.json())

    assert answers == [
        {"accepted": True},
        {"accepted": False, "duplicate": True},
        {"accepted": True},
    ]
    assert [(name, fields["invitee_uri"]) for name, fields in published] == [
        ("calendly.invitee_created", INVITEE),
        ("calendly.invitee_canceled", INVITEE),
    ]


@pytest.mark.parametrize(
    ("payload", "name", "facts"),
    [
        (BOOKED, "calendly.invitee_created", {**FACTS, "old_invitee_uri": None}),
        (MOVED, "calendly.invitee_canceled", {**FACTS, "rescheduled": True}),
    ],
    ids=["booked", "moved"],
)
async def test_a_delivery_publishes_the_identities_of_its_invitee(
    webhooks, tmp_path, published, payload, name, facts
):
    events = deliver(webhooks, tmp_path, json.dumps(payload).encode(), {})

    await getattr(events, f"on_{events.get_action()}")()

    assert published == [(name, facts)]


def test_a_workflow_of_an_app_file_reads_the_invitee_of_a_booking(webhooks, tmp_path):
    app_file = tmp_path / "intro_calls.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
