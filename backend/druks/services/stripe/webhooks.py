import hashlib
import hmac
import time
from datetime import UTC, datetime

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from . import services

# Stripe signs the time of a delivery with its body. An older signature is a replay.
SIGNATURE_TOLERANCE_SECONDS = 300


class PaymentEvent(WebhookEvent):
    event_id: str
    payment_id: str
    # In the smallest unit of the currency, as Stripe gives it: cents for usd.
    amount: int
    currency: str
    customer_id: str | None
    is_live: bool


class PaymentSucceeded(PaymentEvent):
    name = "stripe.payment_succeeded"
    event_label = "A payment succeeds in Stripe"


class PaymentFailed(PaymentEvent):
    name = "stripe.payment_failed"
    event_label = "A payment fails in Stripe"
    failure_code: str | None
    failure_message: str | None


class DisputeEvent(WebhookEvent):
    event_id: str
    dispute_id: str
    charge_id: str
    payment_id: str | None
    # In the smallest unit of the currency, as Stripe gives it: cents for usd.
    amount: int
    currency: str
    reason: str
    status: str
    is_live: bool


class DisputeCreated(DisputeEvent):
    name = "stripe.dispute_created"
    event_label = "A dispute opens in Stripe"
    evidence_due_at: datetime | None


class DisputeClosed(DisputeEvent):
    name = "stripe.dispute_closed"
    event_label = "A dispute closes in Stripe"


class StripeEvents(Webhook):
    """Verifies the signature of Stripe, then publishes each payment and each dispute as
    a normalized fact."""

    provider = "stripe"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await services.Stripe.get()).secrets.get("webhook_secret")
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Stripe is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        if not secret:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "The Stripe connection has no webhook signing secret. Paste the signing "
                "secret of the endpoint in Settings → Connections → Services.",
            )
        # The header is ``t=<time>,v1=<signature>``, with one v1 for each secret of the
        # endpoint while Stripe rolls it.
        pairs = [
            part.split("=", 1)
            for part in self.request.headers.get("stripe-signature", "").split(",")
            if "=" in part
        ]
        sent_at = next((value for name, value in pairs if name == "t"), "")
        expected = hmac.new(
            secret.encode(), f"{sent_at}.".encode() + self.raw_body, hashlib.sha256
        ).hexdigest()
        return (
            sent_at.isascii()
            and sent_at.isdigit()
            and abs(time.time() - int(sent_at)) <= SIGNATURE_TOLERANCE_SECONDS
            and any(
                hmac.compare_digest(expected.encode(), value.encode())
                for name, value in pairs
                if name == "v1"
            )
        )

    def get_delivery_key(self) -> str:
        return self.data["id"]

    def get_action(self) -> str:
        return self.data["type"].replace(".", "_")

    async def on_payment_intent_succeeded(self) -> Response:
        await PaymentSucceeded(**self._payment()).publish()
        return _accepted()

    async def on_payment_intent_payment_failed(self) -> Response:
        # A payment that Stripe refuses before a charge has no error.
        error = self.data["data"]["object"]["last_payment_error"] or {}
        await PaymentFailed(
            **self._payment(),
            failure_code=error.get("decline_code") or error.get("code"),
            failure_message=error.get("message"),
        ).publish()
        return _accepted()

    async def on_charge_dispute_created(self) -> Response:
        due_by = self.data["data"]["object"]["evidence_details"]["due_by"]
        await DisputeCreated(
            **self._dispute(),
            evidence_due_at=datetime.fromtimestamp(due_by, UTC) if due_by else None,
        ).publish()
        return _accepted()

    async def on_charge_dispute_closed(self) -> Response:
        await DisputeClosed(**self._dispute()).publish()
        return _accepted()

    def _payment(self) -> dict:
        """The fields of each payment event, for the payment intent in this delivery."""
        payment = self.data["data"]["object"]
        return {
            "event_id": self.data["id"],
            "payment_id": payment["id"],
            "amount": payment["amount"],
            "currency": payment["currency"],
            "customer_id": payment["customer"],
            "is_live": self.data["livemode"],
        }

    def _dispute(self) -> dict:
        """The fields of each dispute event, for the dispute in this delivery."""
        dispute = self.data["data"]["object"]
        return {
            "event_id": self.data["id"],
            "dispute_id": dispute["id"],
            "charge_id": dispute["charge"],
            "payment_id": dispute["payment_intent"],
            "amount": dispute["amount"],
            "currency": dispute["currency"],
            "reason": dispute["reason"],
            "status": dispute["status"],
            "is_live": self.data["livemode"],
        }


def _accepted() -> Response:
    return JSONResponse({"accepted": True})
