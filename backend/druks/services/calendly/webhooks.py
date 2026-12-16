import time
from datetime import datetime

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from .services import Calendly

# Calendly signs the time of a delivery with its body. Its own examples refuse a signature
# older than 180 seconds, as a replay.
SIGNATURE_TOLERANCE_SECONDS = 180


class InviteeEvent(WebhookEvent):
    # One person on one scheduled event. A reschedule gives the person a new invitee.
    invitee_uri: str
    event_uri: str
    event_type_uri: str
    email: str
    starts_at: datetime
    ends_at: datetime


class InviteeCreated(InviteeEvent):
    name = "calendly.invitee_created"
    event_label = "Somebody books a meeting in Calendly"
    # The invitee that this one replaces, when the person rescheduled.
    old_invitee_uri: str | None


class InviteeCanceled(InviteeEvent):
    name = "calendly.invitee_canceled"
    event_label = "Somebody cancels or moves a meeting in Calendly"
    # True when the person moved the meeting. Calendly then also sends the new invitee.
    rescheduled: bool


class CalendlyEvents(Webhook):
    """Verifies the signature of Calendly, then publishes each new and each canceled invitee
    as a normalized fact. Neither event says that a meeting took place."""

    provider = "calendly"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await Calendly.get()).secrets["webhook_secret"]
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Calendly is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        # The header is t=<unix time>,v1=<hex digest>, and Calendly signs "<t>." and the body.
        header = self.request.headers.get("calendly-webhook-signature", "")
        signature = dict(field.strip().split("=", 1) for field in header.split(",") if "=" in field)
        signed_at = signature.get("t", "")
        verify_hmac_sha256(
            f"{signed_at}.".encode() + self.raw_body, signature.get("v1"), secret, prefix=""
        )
        return abs(time.time() - int(signed_at)) <= SIGNATURE_TOLERANCE_SECONDS

    def get_delivery_key(self) -> str:
        # Calendly sends no delivery id. It creates an invitee once and cancels it once.
        return f"{self.data['event']}:{self.data['payload']['uri']}"

    def get_action(self) -> str:
        return self.data["event"].replace(".", "_")

    async def on_invitee_created(self) -> Response:
        old_invitee_uri = self.data["payload"]["old_invitee"]
        await InviteeCreated(**self._invitee(), old_invitee_uri=old_invitee_uri).publish()
        return JSONResponse({"accepted": True})

    async def on_invitee_canceled(self) -> Response:
        rescheduled = self.data["payload"]["rescheduled"]
        await InviteeCanceled(**self._invitee(), rescheduled=rescheduled).publish()
        return JSONResponse({"accepted": True})

    def _invitee(self) -> dict:
        """The fields of each invitee event, for the invitee in this delivery."""
        invitee = self.data["payload"]
        event = invitee["scheduled_event"]
        return {
            "invitee_uri": invitee["uri"],
            "event_uri": event["uri"],
            "event_type_uri": event["event_type"],
            "email": invitee["email"],
            "starts_at": event["start_time"],
            "ends_at": event["end_time"],
        }
