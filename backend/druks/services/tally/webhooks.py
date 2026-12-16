import base64
import hashlib
import hmac

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from .services import Tally


class FormResponse(WebhookEvent):
    name = "tally.form_response"
    event_label = "Somebody submits a form in Tally"
    event_id: str
    submission_id: str
    form_id: str
    # Tally's fields of the submission as it sends them, each with its key, label, type and
    # value. The key names the field. The label is the text of the question, which can change.
    fields: list[dict]


class TallyEvents(Webhook):
    """Verifies the signature of Tally, then publishes each new submission of a form as a
    fact."""

    provider = "tally"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await Tally.get()).secrets["webhook_secret"]
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Tally is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        # Tally signs the body that it sends with HMAC-SHA256, and sends the digest in base64.
        digest = hmac.new(secret.encode(), self.raw_body, hashlib.sha256).digest()
        return hmac.compare_digest(
            base64.b64encode(digest), self.request.headers.get("tally-signature", "").encode()
        )

    def get_delivery_key(self) -> str:
        # Tally sends a delivery that failed again, with the same event id.
        return self.data["eventId"]

    def get_action(self) -> str:
        return self.data["eventType"].lower()

    async def on_form_response(self) -> Response:
        submission = self.data["data"]
        await FormResponse(
            event_id=self.data["eventId"],
            submission_id=submission["submissionId"],
            form_id=submission["formId"],
            fields=submission["fields"],
        ).publish()
        return JSONResponse({"accepted": True})
