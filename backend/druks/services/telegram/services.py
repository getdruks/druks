from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth

from .client import TelegramClient
from .exceptions import TelegramError


class Telegram(Service):
    """The installation's Telegram bot. Its token acts as the bot in each chat that the bot
    is in."""

    # No host: Telegram takes the token in the path of each request, and the secrets proxy
    # puts a secret only in a header.
    description = (
        "A Telegram bot. In Telegram, send /newbot to [@BotFather](https://t.me/BotFather), "
        "and paste the token that it gives as the API key here. Make up a webhook secret "
        "token of 1 to 256 letters, digits, _ and -, such as the output of "
        "`openssl rand -hex 32`, and paste it too. A person must send the bot a message, or "
        "add it to a group, before the bot can write there. In a group, the bot gets only "
        "the commands and the replies for it, unless it is an admin or you send /setprivacy "
        "to BotFather."
    )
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
