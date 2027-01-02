import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace

import pytest
from conftest import connect_service
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.testing import make_settings

SECRET = "webhook-signing-secret"
QUESTIONS = [
    {"id": "SMEUb7VJz92Q", "ref": "name", "type": "short_text", "title": "What is your name?"},
    {"id": "JwWggjAKtOkA", "ref": "phone", "type": "phone_number", "title": "Your phone?"},
    {"id": "F9M3CArY00dS", "ref": "deck", "type": "file_upload", "title": "Your pitch deck"},
    {"id": "k6TP9oLGgHjl", "ref": "stage", "type": "multiple_choice", "title": "Stage"},
]
# A short text, a file upload and a choice, as Typeform sends them. Ana did not answer the
# question of the phone, so it has no answer.
ANSWERS = [
    {
        "type": "text",
        "text": "Ana Lima",
        "field": {"id": "SMEUb7VJz92Q", "type": "short_text", "ref": "name"},
    },
    {
        "type": "file_url",
        "file_url": "https://api.typeform.com/responses/files/9a1b2c/deck.pdf",
        "field": {"id": "F9M3CArY00dS", "type": "file_upload", "ref": "deck"},
    },
    {
        "type": "choice",
        "choice": {"id": "Fk2BnD0vVo6a", "label": "In progress", "ref": "in_progress"},
        "field": {"id": "k6TP9oLGgHjl", "type": "multiple_choice", "ref": "stage"},
    },
]
RESPONSE = {
    "event_id": "01JF8QK7Z5V1K2W3X4Y5Z6A7B8",
    "event_type": "form_response",
    "form_response": {
        "form_id": "lT4Z3j",
        "token": "a3a12ec67a1365927098a606107fac15",
        "landed_at": "2026-12-12T15:00:00Z",
        "submitted_at": "2026-12-12T15:01:12Z",
        "hidden": {"utm_campaign": "newsletter"},
        "definition": {"id": "lT4Z3j", "title": "Leads", "fields": QUESTIONS},
        "answers": ANSWERS,
    },
}
# The next response, after someone changed the question of the stage and removed the hidden
# field of the form.
NEXT_RESPONSE = {
    "event_id": "01JF8RA2M9C4D5E6F7G8H9J0K1",
    "event_type": "form_response",
    "form_response": {
        "form_id": "lT4Z3j",
        "token": "b7f0c2d94e1a4f6b8c3d5e7f9a1b2c3d",
        "landed_at": "2026-12-12T16:00:00Z",
        "submitted_at": "2026-12-12T16:02:40Z",
        "definition": {
            "id": "lT4Z3j",
            "title": "Leads",
            "fields": [*QUESTIONS[:3], {**QUESTIONS[3], "title": "Deal stage"}],
        },
        "answers": ANSWERS,
    },
}
BODY = json.dumps(RESPONSE).encode()
# The digest of the body in hex, which Typeform does not send.
HEX_DIGEST = hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()
APP_FILE = """
apiVersion: druks/v1
kind: App
name: leads
workflows:
  - name: note_response
    runs:
      onEvent:
        typeform.form_response:
          when: "{{ event.form_id == 'lT4Z3j' }}"
    inputs:
      - {name: response_id, type: text}
    steps:
      - name: note
        run: |
          response_id=$(jq -r .workflow.response_id)
          echo "New Typeform response $response_id" >&2
"""


def sign(body: bytes, secret: str = SECRET) -> str:
    """The Typeform-Signature of ``body``: sha256= and its HMAC-SHA256 with ``secret``, in
    base64."""
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return f"sha256={base64.b64encode(digest).decode()}"


@pytest.fixture
def webhooks(declared_services):
    # No app of the suite uses Typeform, so only these tests declare it.
    service_registry.register(import_module("druks.services.typeform").Typeform)
    return import_module("druks.services.typeform.webhooks")


@pytest.fixture
async def card(webhooks, druks_db):
    await connect_service(
        "typeform",
        identity={"api_host": "api.typeform.com", "alias": "ana", "email": "ana@example.com"},
        secrets={"api_key": "tfp_secret-typeform-token", "webhook_secret": SECRET},
    )


async def test_typeform_delivering_a_response_again_publishes_it_one_time(
    card, druks_client, monkeypatch
):
    published = []

    async def publish(_session, name, **facts):
        published.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)

    for delivery in (RESPONSE, RESPONSE, NEXT_RESPONSE):
        # Druks checks the signature of the bytes that Typeform sent, whatever their spacing.
        body = json.dumps(delivery, indent=2).encode()
        answer = await druks_client.post(
            "/_external/typeform/events/", content=body, headers={"Typeform-Signature": sign(body)}
        )
        assert answer.status_code == 200

    assert published == [
        (
            "typeform.form_response",
            {
                "form_id": "lT4Z3j",
                "response_id": "a3a12ec67a1365927098a606107fac15",
                "submitted_at": datetime(2026, 12, 12, 15, 1, 12, tzinfo=UTC),
                "answers": ANSWERS,
                "hidden": {"utm_campaign": "newsletter"},
            },
        ),
        (
            "typeform.form_response",
            {
                "form_id": "lT4Z3j",
                "response_id": "b7f0c2d94e1a4f6b8c3d5e7f9a1b2c3d",
                "submitted_at": datetime(2026, 12, 12, 16, 2, 40, tzinfo=UTC),
                "answers": ANSWERS,
                "hidden": {},
            },
        ),
    ]


@pytest.mark.parametrize(
    "headers",
    [
        {"typeform-signature": sign(BODY, "another-secret")},
        {"typeform-signature": sign(BODY).removeprefix("sha256=")},
        {"typeform-signature": f"sha256={HEX_DIGEST}"},
        {},
    ],
    ids=["another secret", "no prefix", "hex digest", "no signature"],
)
async def test_a_delivery_that_the_signing_secret_did_not_sign_is_refused(
    webhooks, card, tmp_path, headers
):
    events = webhooks.TypeformEvents(
        request=SimpleNamespace(headers=headers), kwargs={}, settings=make_settings(tmp_path)
    )
    events.raw_body = BODY

    assert not await events.request_is_authentic()


def test_a_workflow_of_an_app_file_starts_on_a_response_to_one_form(webhooks, tmp_path):
    app_file = tmp_path / "leads.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
