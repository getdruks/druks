import base64
import hashlib
import hmac
import time

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from . import services

# Resend signs the time of a delivery with its body. An older signature is a replay.
SIGNATURE_TOLERANCE_SECONDS = 300


class EmailEvent(WebhookEvent):
    # The svix-id of the delivery. Each retry of the delivery has the same one.
    event_id: str
    email_id: str
    # The recipients that the event is about.
    to: list[str]


class EmailDelivered(EmailEvent):
    name = "resend.email_delivered"
    event_label = "An email arrives at its recipient in Resend"


class EmailBounced(EmailEvent):
    name = "resend.email_bounced"
    event_label = "An email bounces in Resend"
    bounce_type: str
    bounce_subtype: str
    bounce_message: str


class ResendEvents(Webhook):
    """Verifies the signature that Resend makes through Svix, then publishes each delivered
    and each bounced email as a normalized fact."""

    provider = "resend"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await services.Resend.get()).secrets.get("webhook_secret")
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Resend is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        if not secret:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "The Resend connection has no webhook signing secret. Paste the signing "
                "secret of the webhook in Settings → Connections → Services.",
            )
        headers = self.request.headers
        delivery_id = headers.get("svix-id", "")
        sent_at = headers.get("svix-timestamp", "")
        # Svix signs with the bytes that the secret holds in base64 after ``whsec_``.
        key = base64.b64decode(secret.removeprefix("whsec_"))
        signed = f"{delivery_id}.{sent_at}.".encode() + self.raw_body
        expected = b"v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
        # The header is a list of signatures, separated by spaces, each ``v1,<signature>``.
        signatures = headers.get("svix-signature", "").split()
        return (
            sent_at.isascii()
            and sent_at.isdigit()
            and abs(time.time() - int(sent_at)) <= SIGNATURE_TOLERANCE_SECONDS
            and any(hmac.compare_digest(expected, signature.encode()) for signature in signatures)
        )

    def get_delivery_key(self) -> str:
        return self.request.headers["svix-id"]

    def get_action(self) -> str:
        return self.data["type"].replace(".", "_")

    async def on_email_delivered(self) -> Response:
        await EmailDelivered(**self._email()).publish()
        return JSONResponse({"accepted": True})

    async def on_email_bounced(self) -> Response:
        bounce = self.data["data"]["bounce"]
        await EmailBounced(
            **self._email(),
            bounce_type=bounce["type"],
            bounce_subtype=bounce["subType"],
            bounce_message=bounce["message"],
        ).publish()
        return JSONResponse({"accepted": True})

    def _email(self) -> dict:
        """The fields of each email event, for the email of this delivery."""
        email = self.data["data"]
        return {
            "event_id": self.get_delivery_key(),
            "email_id": email["email_id"],
            "to": email["to"],
        }
