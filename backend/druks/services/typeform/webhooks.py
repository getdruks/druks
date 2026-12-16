import base64
import hashlib
import hmac
from datetime import datetime

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from .services import Typeform


class FormResponse(WebhookEvent):
    name = "typeform.form_response"
    event_label = "Somebody submits a form in Typeform"
    form_id: str
    # The token of the response, which the Responses API calls response_id. Its before and
    # after cursors take it.
    response_id: str
    submitted_at: datetime
    # Typeform's answers as it sends them, each with its type, its value under the name of
    # its type, and the id, the type and the ref of its field. A question that the respondent
    # did not answer has no answer. An answer names its field by id, not by its question.
    answers: list[dict]
    # The value of each hidden field of the form, by its name.
    hidden: dict


class TypeformEvents(Webhook):
    """Verifies the signature of Typeform, then publishes each new response to a form as a
    fact."""

    provider = "typeform"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await Typeform.get()).secrets["webhook_secret"]
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Typeform is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        # Typeform signs the body with HMAC-SHA256, and sends sha256= and the digest in base64.
        digest = hmac.new(secret.encode(), self.raw_body, hashlib.sha256).digest()
        return hmac.compare_digest(
            b"sha256=" + base64.b64encode(digest),
            self.request.headers.get("typeform-signature", "").encode(),
        )

    def get_delivery_key(self) -> str:
        # Typeform sends a delivery that failed again, with the same event type and response.
        return f"{self.data['event_type']}:{self.data['form_response']['token']}"

    def get_action(self) -> str:
        return self.data["event_type"]

    async def on_form_response(self) -> Response:
        form_response = self.data["form_response"]
        await FormResponse(
            form_id=form_response["form_id"],
            response_id=form_response["token"],
            submitted_at=form_response["submitted_at"],
            answers=form_response["answers"],
            # Typeform sends hidden only for a form with hidden fields.
            hidden=form_response.get("hidden", {}),
        ).publish()
        return JSONResponse({"accepted": True})
