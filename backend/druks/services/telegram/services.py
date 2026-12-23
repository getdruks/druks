from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth

from .client import TelegramClient
from .exceptions import TelegramError


class Telegram(Service):
    """The installation's Telegram bot. Its token acts as the bot in each chat that the bot
    is in."""

    # No host: Telegram takes the token in the path of each request, and the secrets proxy
    # puts a secret only in a header.
    description = "Sends and receives messages in Telegram as a bot."
    docs = "https://docs.druks.ai/services/telegram#connect-a-bot"
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            title="Webhook secret token",
            description=(
                "1 to 256 letters, digits, _ and -. Druks gives it to Telegram when an app "
                "registers the webhook, and refuses each update that does not carry it."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username of the bot, from ``getMe``."""
        client = TelegramClient(
            settings.api_key.get_secret_value(), settings.webhook_secret.get_secret_value()
        )
        try:
            bot = await client.get_me()
        except TelegramError as error:
            raise ServiceConnectError(str(error)) from error
        # Telegram documents the username of a bot as optional, and the card shows a fact
        # as text.
        return {"username": bot.get("username", "")}

    @classmethod
    async def get_client(cls) -> TelegramClient:
        """The Telegram calls of the bot whose token the card holds."""
        row = await cls.get()
        return TelegramClient(row.secrets["api_key"], row.secrets["webhook_secret"])
