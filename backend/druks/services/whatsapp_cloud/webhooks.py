import hashlib
import hmac

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from .services import WhatsappCloud


class MessageReceived(WebhookEvent):
    name = "whatsapp_cloud.message_received"
    event_label = "Somebody writes a message in WhatsApp"
    message_id: str
    # Meta leaves out the phone number of a person whose username hides it.
    sender: str | None
    sender_user_id: str | None
    type: str
    text: str | None
    message: dict


class MessageStatusUpdated(WebhookEvent):
    name = "whatsapp_cloud.message_status_updated"
    event_label = "The status of a message changes in WhatsApp"
    message_id: str
    status: str
    recipient: str | None
    recipient_user_id: str | None
    error_code: int | None
    error_details: str | None


class WhatsappCloudEvents(Webhook):
    """Answers Meta's check of the address, verifies the signature of Meta, and publishes each
    message to the phone number of the card and each status of a message that it sent."""

    provider = "whatsapp_cloud"
    category = "events"

    async def respond_to_check(self) -> Response:
        # Meta checks the address each time that an operator saves it in the App Dashboard.
        query = self.request.query_params
        token = await self._get_secret("verify_token")
        if hmac.compare_digest(query.get("hub.verify_token", "").encode(), token.encode()):
            return PlainTextResponse(query.get("hub.challenge", ""))
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "The verify token is not the one of the WhatsApp Cloud card. Give Meta the verify "
            "token of the card.",
        )

    async def request_is_authentic(self) -> bool:
        verify_hmac_sha256(
            self.raw_body,
            self.request.headers.get("x-hub-signature-256"),
            await self._get_secret("app_secret"),
        )
        return True

    def get_delivery_key(self) -> str:
        # Meta sends no delivery id. A retry sends the same body, so its digest is the dedup key.
        return hashlib.sha256(self.raw_body).hexdigest()[:16]

    def get_action(self) -> str:
        return self.data["object"]

    async def on_whatsapp_business_account(self) -> Response:
        phone_number_id = (await WhatsappCloud.get()).identity["phone_number_id"]
        # One delivery can hold the changes of other fields, and of each phone number of the
        # Meta app.
        values = [
            change["value"]
            for entry in self.data["entry"]
            for change in entry["changes"]
            if change["field"] == "messages"
            and change["value"]["metadata"]["phone_number_id"] == phone_number_id
        ]
        for value in values:
            for message in value.get("messages", []):
                await MessageReceived(
                    message_id=message["id"],
                    sender=message.get("from"),
                    sender_user_id=message.get("from_user_id"),
                    type=message["type"],
                    text=message["text"]["body"] if message["type"] == "text" else None,
                    message=message,
                ).publish()
            for update in value.get("statuses", []):
                error = update.get("errors", [{}])[0]
                await MessageStatusUpdated(
                    message_id=update["id"],
                    status=update["status"],
                    recipient=update.get("recipient_id"),
                    recipient_user_id=update.get("recipient_user_id"),
                    error_code=error.get("code"),
                    error_details=error.get("error_data", {}).get("details"),
                ).publish()
        return JSONResponse({"accepted": True})

    async def _get_secret(self, name: str) -> str:
        try:
            row = await WhatsappCloud.get()
        except ServiceNotConnectedError as error:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
        if secret := row.secrets.get(name):
            return secret
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            f"The WhatsApp Cloud card has no {name.replace('_', ' ')}. Paste it on the card in "
            "Settings → Connections → Services.",
        )
