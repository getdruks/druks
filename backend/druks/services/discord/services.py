from pydantic import BaseModel

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import DiscordClient


class Discord(Service):
    """The installation's Discord bot. Its token acts as the bot in each server that added it,
    with the permissions of the bot in each channel."""

    description = "Reads and sends messages in Discord as a bot."
    docs = "https://docs.druks.ai/services/discord#connect-a-bot"
    host = "discord.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            return f"Bot {login.secrets['api_key']}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username of the bot, from ``GET /users/@me``."""
        client = DiscordClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            bot = await client.request("GET", "/users/@me")
        return {"username": bot["username"]}

    @classmethod
    async def get_client(cls) -> DiscordClient:
        """The Discord calls of the bot whose token the card holds."""
        return DiscordClient(cls.host, (await cls.get()).secrets["api_key"])
