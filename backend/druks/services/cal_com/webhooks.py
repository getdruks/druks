import hashlib
from datetime import datetime

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from . import services


class BookingEvent(WebhookEvent):
    booking_uid: str
    event_type_id: int
    starts_at: datetime
    ends_at: datetime
    organizer_email: str
    # For a booking link with seats, Cal.com names the attendee of the seat only.
    attendee_emails: list[str]


class BookingCreated(BookingEvent):
    name = "cal_com.booking_created"
    event_label = "Somebody books a meeting in Cal.com"


class BookingRescheduled(BookingEvent):
    name = "cal_com.booking_rescheduled"
    event_label = "Somebody moves a meeting in Cal.com"
    # The booking that this one replaces. Cal.com cancelled it.
    previous_booking_uid: str


class BookingCancelled(BookingEvent):
    name = "cal_com.booking_cancelled"
    event_label = "Somebody cancels a meeting in Cal.com"
    cancellation_reason: str | None


class CalComEvents(Webhook):
    """Verifies the signature of Cal.com, then publishes each new, moved and cancelled
    booking as a normalized fact."""

    provider = "cal_com"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await services.CalCom.get()).secrets.get("webhook_secret", "")
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Cal.com is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        # Cal.com signs the body alone, with no prefix and no time.
        verify_hmac_sha256(
            self.raw_body, self.request.headers.get("x-cal-signature-256"), secret, prefix=""
        )
        return True

    def get_delivery_key(self) -> str:
        # Cal.com sends no delivery id. The body holds the time of its event, so the digest of
        # the body is the dedup key.
        return hashlib.sha256(self.raw_body).hexdigest()[:16]

    def get_action(self) -> str:
        return self.data["triggerEvent"].lower()

    async def on_booking_created(self) -> Response:
        await BookingCreated(**self._booking()).publish()
        return _accepted()

    async def on_booking_rescheduled(self) -> Response:
        previous = self.data["payload"]["rescheduleUid"]
        await BookingRescheduled(**self._booking(), previous_booking_uid=previous).publish()
        return _accepted()

    async def on_booking_cancelled(self) -> Response:
        # A cancel can give no reason.
        reason = self.data["payload"].get("cancellationReason")
        await BookingCancelled(**self._booking(), cancellation_reason=reason).publish()
        return _accepted()

    def _booking(self) -> dict:
        """The fields of each booking event, for the booking in this delivery."""
        booking = self.data["payload"]
        return {
            "booking_uid": booking["uid"],
            "event_type_id": booking["eventTypeId"],
            "starts_at": booking["startTime"],
            "ends_at": booking["endTime"],
            "organizer_email": booking["organizer"]["email"],
            "attendee_emails": [attendee["email"] for attendee in booking["attendees"]],
        }


def _accepted() -> Response:
    return JSONResponse({"accepted": True})
