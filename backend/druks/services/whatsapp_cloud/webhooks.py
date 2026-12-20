from fastapi.responses import JSONResponse, Response

from druks.services.meta.webhooks import MetaEvents
from druks.webhooks import WebhookEvent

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


class WhatsappCloudEvents(MetaEvents):
    """Publishes each message to the phone number of the card and each status of a message
    that it sent."""

    provider = "whatsapp_cloud"
    category = "events"
    service = WhatsappCloud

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
