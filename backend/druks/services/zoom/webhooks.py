import hashlib
import hmac
import time
from datetime import datetime

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from . import services

# Zoom signs the time of a delivery with its body. An older signature is a replay.
SIGNATURE_TOLERANCE_SECONDS = 300


class RecordingCompleted(WebhookEvent):
    name = "zoom.recording_completed"
    event_label = "A cloud recording is ready in Zoom"
    meeting_id: str
    meeting_uuid: str
    topic: str
    host_id: str
    host_email: str | None
    started_at: datetime
    duration_minutes: int


class ZoomEvents(Webhook):
    """Verifies the signature of Zoom, answers the check of the endpoint, and publishes
    each finished cloud recording as a normalized fact."""

    provider = "zoom"
    category = "events"

    async def request_is_authentic(self) -> bool:
        sent_at = self.request.headers.get("x-zm-request-timestamp", "")
        expected = self._sign(await self._get_secret(), f"v0:{sent_at}:".encode() + self.raw_body)
        return (
            sent_at.isascii()
            and sent_at.isdigit()
            and abs(time.time() - int(sent_at)) <= SIGNATURE_TOLERANCE_SECONDS
            and hmac.compare_digest(
                f"v0={expected}".encode(), self.request.headers.get("x-zm-signature", "").encode()
            )
        )

    def get_delivery_key(self) -> str:
        # Zoom sends no delivery id. A retry sends the same body, so its digest is the
        # dedup key.
        return hashlib.sha256(self.raw_body).hexdigest()[:16]

    def get_action(self) -> str:
        return self.data["event"].replace(".", "_")

    async def on_endpoint_url_validation(self) -> Response:
        # Zoom checks the endpoint when an operator adds it, and again from time to time:
        # the answer signs the token of the check with the secret token.
        token = self.data["payload"]["plainToken"]
        return JSONResponse(
            {
                "plainToken": token,
                "encryptedToken": self._sign(await self._get_secret(), token.encode()),
            }
        )

    async def on_recording_completed(self) -> Response:
        meeting = self.data["payload"]["object"]
        await RecordingCompleted(
            meeting_id=str(meeting["id"]),
            meeting_uuid=meeting["uuid"],
            topic=meeting["topic"],
            host_id=meeting["host_id"],
            host_email=meeting.get("host_email"),
            started_at=datetime.fromisoformat(meeting["start_time"]),
            duration_minutes=meeting["duration"],
        ).publish()
        return JSONResponse({"accepted": True})

    async def _get_secret(self) -> str:
        try:
            secret = (await services.Zoom.get()).secrets.get("webhook_secret")
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Zoom is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        if secret:
            return secret
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "The Zoom connection has no webhook secret token. Paste the secret token of "
            "the event subscription in Settings → Connections → Services.",
        )

    @staticmethod
    def _sign(secret: str, message: bytes) -> str:
        return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
