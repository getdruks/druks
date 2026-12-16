import hmac

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from . import services


class UpdateReceived(WebhookEvent):
    name = "telegram.update_received"
    event_label = "The bot gets an update in Telegram"
    update_id: int
    # The one optional field that the update holds, such as message or callback_query.
    update_type: str
    # An update that is about no chat, such as an inline query, has neither, and an update
    # about a member of a chat has no message.
    chat_id: int | None
    message_id: int | None
    update: dict


class TelegramUpdates(Webhook):
    """Checks the webhook secret token of the card on each update of the bot, and publishes
    the update with its chat and its message."""

    provider = "telegram"
    category = "updates"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await services.Telegram.get()).secrets["webhook_secret"]
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Telegram is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        sent = self.request.headers.get("x-telegram-bot-api-secret-token", "")
        return hmac.compare_digest(sent.encode(), secret.encode())

    def get_delivery_key(self) -> str:
        return str(self.data["update_id"])

    def get_action(self) -> str:
        return "update"

    async def on_update(self) -> Response:
        update_type = next(name for name in self.data if name != "update_id")
        item = self.data[update_type]
        # A callback query holds the message of the button that the person pressed.
        message = item.get("message") or item
        await UpdateReceived(
            update_id=self.data["update_id"],
            update_type=update_type,
            chat_id=message.get("chat", {}).get("id"),
            message_id=message.get("message_id"),
            update=self.data,
        ).publish()
        return JSONResponse({"accepted": True})
