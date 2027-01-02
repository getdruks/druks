import hashlib
import hmac
import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import connect_service
from druks.registry import service_registry
from druks.testing import make_settings
from fastapi import HTTPException

PHONE_NUMBER_ID = "106540352242922"
APP_SECRET = "6f1d2e9c0b8a7f3e5d4c"
VERIFY_TOKEN = "lucky-shrub"
MESSAGE = {
    "from": "16505551234",
    "from_user_id": "US.13491208655302741918",
    "id": "wamid.HBgLMTY1MDM4Nzk0MzkVAgASGBQzQTRBNjU5OUFFRTAzODEwMTQ0RgA=",
    "timestamp": "1749416383",
    "type": "text",
    "text": {"body": "Does it come in another color?"},
}
DETAILS = "More than 24 hours have passed since the recipient last replied to the sender number."
# A free-form message that the number sent after the customer service window closed.
FAILED = {
    "id": "wamid.HBgLMTY1MDM4Nzk0MzkVAgARGBI3MTE5MjVBOTE3MDk5QUVFM0YA",
    "status": "failed",
    "timestamp": "1750263773",
    "recipient_id": "16505551234",
    "errors": [
        {
            "code": 131047,
            "title": "Re-engagement message",
            "message": "Re-engagement message",
            "error_data": {"details": DETAILS},
        }
    ],
}


def change(phone_number_id: str, **value) -> dict:
    """One change of the field messages, to the phone number ``phone_number_id``."""
    metadata = {"display_phone_number": "15550783881", "phone_number_id": phone_number_id}
    return {
        "field": "messages",
        "value": {"messaging_product": "whatsapp", "metadata": metadata, **value},
    }


def delivered(*changes: dict) -> dict:
    """The body of one delivery of Meta."""
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "102290129340398", "changes": list(changes)}],
    }


def receive(tmp_path, request: SimpleNamespace):
    """The webhook of WhatsApp Cloud, on ``request``."""
    return import_module("druks.services.whatsapp_cloud.webhooks").WhatsappCloudEvents(
        request=request, kwargs={}, settings=make_settings(tmp_path)
    )


def delivery(tmp_path, payload: dict, *, secret: str = APP_SECRET):
    """One delivery of Meta, signed with ``secret``."""
    body = json.dumps(payload).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    request = SimpleNamespace(
        headers={"x-hub-signature-256": f"sha256={signature}"}, body=AsyncMock(return_value=body)
    )
    events = receive(tmp_path, request)
    events.raw_body = body
    return events


@pytest.fixture(autouse=True)
async def whatsapp_cloud(declared_services, druks_db):
    # No app of the suite uses WhatsApp Cloud, so only these tests declare it.
    service_registry.register(import_module("druks.services.whatsapp_cloud").WhatsappCloud)
    await connect_service(
        "whatsapp_cloud",
        identity={"phone_number_id": PHONE_NUMBER_ID},
        secrets={"api_key": "EAAJB", "app_secret": APP_SECRET, "verify_token": VERIFY_TOKEN},
    )


@pytest.fixture
def published(monkeypatch):
    events = []

    async def publish(_session, name, **facts):
        events.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)
    return events


async def test_a_delivery_is_authentic_only_with_the_signature_of_the_app_secret(tmp_path):
    payload = delivered(change(PHONE_NUMBER_ID, messages=[MESSAGE]))

    assert await delivery(tmp_path, payload).request_is_authentic()
    with pytest.raises(HTTPException) as refused:
        await delivery(tmp_path, payload, secret="another-app-secret").request_is_authentic()
    assert refused.value.status_code == 401


async def test_the_check_of_the_address_gets_the_challenge_only_with_the_verify_token(tmp_path):
    def check(token: str):
        query = {"hub.mode": "subscribe", "hub.challenge": "1158201444", "hub.verify_token": token}
        return receive(tmp_path, SimpleNamespace(query_params=query)).respond_to_check()

    assert (await check(VERIFY_TOKEN)).body == b"1158201444"
    with pytest.raises(HTTPException) as refused:
        await check("another-token")
    assert refused.value.status_code == 403


async def test_a_delivery_publishes_the_messages_and_statuses_of_the_number_of_the_card(
    tmp_path, published
):
    template_approved = {
        "field": "message_template_status_update",
        "value": {"event": "APPROVED", "message_template_name": "order_shipped"},
    }
    payload = delivered(
        change(PHONE_NUMBER_ID, messages=[MESSAGE]),
        template_approved,
        change(PHONE_NUMBER_ID, statuses=[FAILED]),
        change("209876543210987", messages=[{**MESSAGE, "id": "wamid.another-number"}]),
    )
    events = delivery(tmp_path, payload)

    await getattr(events, f"on_{events.get_action()}")()

    assert published == [
        (
            "whatsapp_cloud.message_received",
            {
                "message_id": MESSAGE["id"],
                "sender": "16505551234",
                "sender_user_id": "US.13491208655302741918",
                "type": "text",
                "text": "Does it come in another color?",
                "message": MESSAGE,
            },
        ),
        (
            "whatsapp_cloud.message_status_updated",
            {
                "message_id": FAILED["id"],
                "status": "failed",
                "recipient": "16505551234",
                "recipient_user_id": None,
                "error_code": 131047,
                "error_details": DETAILS,
            },
        ),
    ]


async def test_a_delivery_that_meta_sends_again_publishes_nothing(tmp_path, druks_db, published):
    payload = delivered(change(PHONE_NUMBER_ID, messages=[MESSAGE]))

    await delivery(tmp_path, payload).respond(druks_db)
    again = await delivery(tmp_path, payload).respond(druks_db)

    assert [name for name, _ in published] == ["whatsapp_cloud.message_received"]
    assert json.loads(again.body) == {"accepted": False, "duplicate": True}
