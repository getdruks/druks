import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import connect_service
from druks.registry import service_registry
from druks.testing import make_settings

RECORDING = {
    "event": "recording.completed",
    "payload": {
        "object": {
            "id": 1234567890,
            "uuid": "dj12vck6sdTn6yy7qdy3dQ==",
            "host_id": "x1yCzABCDEfg23HiJKl4mN",
            "host_email": "ana@example.com",
            "topic": "Weekly sync",
            "start_time": "2026-01-01T09:00:00Z",
            "duration": 45,
        }
    },
}


@pytest.fixture(autouse=True)
def zoom(declared_services):
    # No app of the suite uses Zoom, so only these tests declare it.
    from druks.services.zoom import Zoom

    service_registry.register(Zoom)


def _delivery(tmp_path, *, payload, secret="token_1", age=0):
    """One delivery of Zoom, signed with ``secret`` ``age`` seconds ago."""
    from druks.services.zoom.webhooks import ZoomEvents

    body = json.dumps(payload).encode()
    signed_at = int(time.time()) - age
    signature = hmac.new(
        secret.encode(), f"v0:{signed_at}:".encode() + body, hashlib.sha256
    ).hexdigest()
    events = ZoomEvents(
        request=SimpleNamespace(
            headers={"x-zm-request-timestamp": str(signed_at), "x-zm-signature": f"v0={signature}"}
        ),
        kwargs={},
        settings=make_settings(tmp_path),
    )
    events.raw_body = body
    return events


async def _connect_zoom():
    await connect_service(
        "zoom",
        identity={"client_id": "client"},
        secrets={"client_secret": "secret", "webhook_secret": "token_1"},
    )


@pytest.mark.parametrize(
    ("secret", "age", "is_authentic"),
    [("token_1", 0, True), ("token_2", 0, False), ("token_1", 600, False)],
)
async def test_a_delivery_is_authentic_only_with_a_new_signature_of_the_secret_token(
    tmp_path, druks_db, secret, age, is_authentic
):
    await _connect_zoom()
    events = _delivery(tmp_path, payload=RECORDING, secret=secret, age=age)

    assert await events.request_is_authentic() is is_authentic


async def test_the_check_of_the_endpoint_gets_its_token_signed_with_the_secret_token(
    tmp_path, druks_db
):
    await _connect_zoom()
    payload = {
        "event": "endpoint.url_validation",
        "payload": {"plainToken": "qgg8vlvZRS6UYooatFL8Aw"},
    }
    events = _delivery(tmp_path, payload=payload)

    response = await getattr(events, f"on_{events.get_action()}")()

    assert json.loads(response.body) == {
        "plainToken": "qgg8vlvZRS6UYooatFL8Aw",
        "encryptedToken": hmac.new(
            b"token_1", b"qgg8vlvZRS6UYooatFL8Aw", hashlib.sha256
        ).hexdigest(),
    }


async def test_a_finished_recording_names_its_meeting_and_its_host(tmp_path, monkeypatch):
    published = []

    async def _emit(_session, event_type, **kwargs):
        published.append((event_type, kwargs))

    monkeypatch.setattr("druks.signals.publish", _emit)
    events = _delivery(tmp_path, payload=RECORDING)

    await getattr(events, f"on_{events.get_action()}")()

    assert published == [
        (
            "zoom.recording_completed",
            {
                "meeting_id": "1234567890",
                "meeting_uuid": "dj12vck6sdTn6yy7qdy3dQ==",
                "topic": "Weekly sync",
                "host_id": "x1yCzABCDEfg23HiJKl4mN",
                "host_email": "ana@example.com",
                "started_at": datetime(2026, 1, 1, 9, tzinfo=UTC),
                "duration_minutes": 45,
            },
        )
    ]
