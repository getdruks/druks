import base64
import hashlib
import hmac
import json
from importlib import import_module
from types import SimpleNamespace

import pytest
from conftest import connect_service
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.testing import make_settings

SECRET = "webhook-signing-secret"
# A hidden field, a multiple choice and a file upload, as Tally sends them.
FIELDS = [
    {
        "key": "question_mVGEg3_8b5711e3-f6a2-4e25-9e68-5d730598c681",
        "label": "utm_campaign",
        "type": "HIDDEN_FIELDS",
        "value": "newsletter",
    },
    {
        "key": "question_3qL4Gm",
        "label": "Stage",
        "type": "MULTIPLE_CHOICE",
        "value": ["e7bfbbc6-c2e6-4821-8670-72ed1cb31cd5"],
        "options": [
            {"id": "ec321dc4-b50d-4270-8df0-0e38c898762a", "text": "Not started"},
            {"id": "e7bfbbc6-c2e6-4821-8670-72ed1cb31cd5", "text": "In progress"},
        ],
    },
    {
        "key": "question_nW2ONw",
        "label": "Pitch deck",
        "type": "FILE_UPLOAD",
        "value": [
            {
                "id": "5mDNqw",
                "name": "deck.pdf",
                "url": "https://storage.googleapis.com/tally-response-assets/VwbNEw/deck.pdf",
                "mimeType": "application/pdf",
                "size": 16233,
            }
        ],
    },
]
SUBMISSION = {
    "eventId": "a4cb511e-d513-4fa5-baee-b815d718dfd1",
    "eventType": "FORM_RESPONSE",
    "createdAt": "2026-12-12T15:00:21.889Z",
    "data": {
        "responseId": "2wgx4n",
        "submissionId": "2wgx4n",
        "respondentId": "dwQKYm",
        "formId": "VwbNEw",
        "formName": "Leads",
        "createdAt": "2026-12-12T15:00:21.000Z",
        "fields": FIELDS,
    },
}
# The next submission, after someone renamed the question of the stage.
RENAMED = [FIELDS[0], {**FIELDS[1], "label": "Deal stage"}, FIELDS[2]]
NEXT_SUBMISSION = {
    **SUBMISSION,
    "eventId": "0d2f6c1e-4b7a-4c55-9b1f-3e8a2d7c9f10",
    "data": {
        **SUBMISSION["data"],
        "responseId": "3Ex8Dl",
        "submissionId": "3Ex8Dl",
        "fields": RENAMED,
    },
}
BODY = json.dumps(SUBMISSION).encode()
APP_FILE = """
apiVersion: druks/v1
kind: App
name: leads
workflows:
  - name: read_lead
    runs:
      onEvent:
        tally.form_response:
          when: "{{ event.form_id == 'VwbNEw' }}"
    inputs:
      - {name: submission_id, type: text}
    steps:
      - name: read
        run: |
          submission_id=$(jq -r .workflow.submission_id)
          curl -s "https://api.tally.so/forms/VwbNEw/submissions/$submission_id" \\
            -H "Authorization: Bearer $TALLY_API_KEY" >&2
        secrets: [tally.api_key]
"""


def sign(body: bytes, secret: str = SECRET) -> str:
    """The Tally-Signature of ``body``: its HMAC-SHA256 with ``secret``, in base64."""
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


@pytest.fixture
def webhooks(declared_services):
    # No app of the suite uses Tally, so only these tests declare it.
    service_registry.register(import_module("druks.services.tally").Tally)
    return import_module("druks.services.tally.webhooks")


@pytest.fixture
async def card(webhooks, druks_db):
    await connect_service(
        "tally",
        identity={"email": "ana@example.com"},
        secrets={"api_key": "tly-secret-key", "webhook_secret": SECRET},
    )


async def test_tally_delivering_a_submission_again_publishes_it_one_time(
    card, druks_client, monkeypatch
):
    published = []

    async def publish(_session, name, **facts):
        published.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)

    for submission in (SUBMISSION, SUBMISSION, NEXT_SUBMISSION):
        # Druks checks the signature of the bytes that Tally sent, whatever their spacing.
        body = json.dumps(submission, indent=2).encode()
        answer = await druks_client.post(
            "/_external/tally/events/", content=body, headers={"Tally-Signature": sign(body)}
        )
        assert answer.status_code == 200

    assert published == [
        (
            "tally.form_response",
            {
                "event_id": "a4cb511e-d513-4fa5-baee-b815d718dfd1",
                "submission_id": "2wgx4n",
                "form_id": "VwbNEw",
                "fields": FIELDS,
            },
        ),
        (
            "tally.form_response",
            {
                "event_id": "0d2f6c1e-4b7a-4c55-9b1f-3e8a2d7c9f10",
                "submission_id": "3Ex8Dl",
                "form_id": "VwbNEw",
                "fields": RENAMED,
            },
        ),
    ]


@pytest.mark.parametrize(
    "headers",
    [
        {"tally-signature": sign(BODY, "another-secret")},
        {"tally-signature": hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()},
        {},
    ],
    ids=["another secret", "hex digest", "no signature"],
)
async def test_a_delivery_that_the_signing_secret_did_not_sign_is_refused(
    webhooks, card, tmp_path, headers
):
    events = webhooks.TallyEvents(
        request=SimpleNamespace(headers=headers), kwargs={}, settings=make_settings(tmp_path)
    )
    events.raw_body = BODY

    assert not await events.request_is_authentic()


def test_a_workflow_of_an_app_file_starts_on_a_submission_of_one_form(webhooks, tmp_path):
    app_file = tmp_path / "leads.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
