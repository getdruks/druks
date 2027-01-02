import json
import time
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from druks.testing import make_settings
from fastapi import HTTPException

# The example of Svix's guide to checking a signature by hand. Resend signs through Svix.
SECRET = "whsec_plJ3nmyCDGBKInavdOK15jsl"
DELIVERY_ID = "msg_loFOjxBNrRLzqYUf"
SIGNED_AT = 1731705121
BODY = b'{"event_type":"ping","data":{"success":true}}'
SIGNATURE = "v1,rAvfW3dJ/X/qxhsaXPOyyCGmRKsaKWcsNccKXlIktD0="
# The signature of another example of Svix, with another secret.
OTHER_SIGNATURE = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
EMAIL = {
    "created_at": "2026-12-12T10:00:00.000Z",
    "email_id": "56761188-7520-42d8-8898-ff6fc54ce618",
    "message_id": "<111-222-333@email.example.com>",
    "from": "Acme <billing@acme.example>",
    "to": ["ana@example.com"],
    "subject": "Your invoice",
    "tags": {"invoice": "42"},
}
BOUNCE = {
    "message": (
        "The recipient's email address is on the suppression list because it has a recent "
        "history of producing hard bounces."
    ),
    "subType": "Suppressed",
    "type": "Permanent",
}


@pytest.fixture
def webhooks(declared_services, monkeypatch):
    # No app of the suite uses Resend, so only these tests declare it.
    module = import_module("druks.services.resend.webhooks")
    card = SimpleNamespace(identity={}, secrets={"api_key": "re_key", "webhook_secret": SECRET})
    monkeypatch.setattr(module.services.Resend, "get", AsyncMock(return_value=card))
    return module


def deliver(webhooks, tmp_path, *, body=BODY, signature=SIGNATURE):
    """A delivery of Resend, with the id and the time of the example of Svix."""
    events = webhooks.ResendEvents(
        request=SimpleNamespace(
            headers={
                "svix-id": DELIVERY_ID,
                "svix-timestamp": str(SIGNED_AT),
                "svix-signature": signature,
            }
        ),
        kwargs={},
        settings=make_settings(tmp_path),
    )
    events.raw_body = body
    return events


@pytest.mark.parametrize(
    ("signature", "age", "is_authentic"),
    [
        (SIGNATURE, 0, True),
        (f"{OTHER_SIGNATURE} {SIGNATURE}", 0, True),
        (OTHER_SIGNATURE, 0, False),
        (SIGNATURE, 600, False),
    ],
    ids=["signed", "one of two signatures", "another secret", "old"],
)
async def test_a_delivery_is_authentic_only_with_a_new_signature_of_the_signing_secret(
    webhooks, tmp_path, monkeypatch, signature, age, is_authentic
):
    monkeypatch.setattr(time, "time", lambda: SIGNED_AT + age)
    events = deliver(webhooks, tmp_path, signature=signature)

    assert await events.request_is_authentic() is is_authentic


async def test_a_card_with_no_signing_secret_refuses_each_delivery(webhooks, tmp_path, monkeypatch):
    card = SimpleNamespace(identity={}, secrets={"api_key": "re_key"})
    monkeypatch.setattr(webhooks.services.Resend, "get", AsyncMock(return_value=card))

    with pytest.raises(HTTPException) as refused:
        await deliver(webhooks, tmp_path).request_is_authentic()

    assert refused.value.status_code == 401
    assert "no webhook signing secret" in refused.value.detail


@pytest.mark.parametrize(
    ("payload", "name", "facts"),
    [
        ({"type": "email.delivered", "data": EMAIL}, "resend.email_delivered", {}),
        (
            {"type": "email.bounced", "data": {**EMAIL, "bounce": BOUNCE}},
            "resend.email_bounced",
            {
                "bounce_type": "Permanent",
                "bounce_subtype": "Suppressed",
                "bounce_message": BOUNCE["message"],
            },
        ),
    ],
    ids=["delivered", "bounced"],
)
async def test_a_delivery_publishes_the_event_of_its_email(
    webhooks, tmp_path, monkeypatch, payload, name, facts
):
    published = []

    async def _emit(_session, event_type, **kwargs):
        published.append((event_type, kwargs))

    monkeypatch.setattr("druks.signals.publish", _emit)
    events = deliver(webhooks, tmp_path, body=json.dumps(payload).encode())

    await getattr(events, f"on_{events.get_action()}")()

    assert published == [
        (
            name,
            {
                "event_id": DELIVERY_ID,
                "email_id": "56761188-7520-42d8-8898-ff6fc54ce618",
                "to": ["ana@example.com"],
                **facts,
            },
        )
    ]
