import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import DiscordClient
from .exceptions import DiscordError

logger = logging.getLogger(__name__)


class Discord(Service):
    """The installation's Discord bot. Its token acts as the bot in each server that added it,
    with the permissions of the bot in each channel."""

    description = (
        "A Discord bot. In the [Developer Portal](https://discord.com/developers/applications) "
        "of Discord, create an app. On its Bot page, click Reset Token, and paste the token as "
        "the API key here. To read the text of messages, turn on Message Content Intent on the "
        "same page. On the Installation page, give Guild Install the scope bot and the "
        "permissions View Channels, Read Message History, Send Messages and Attach Files. Then "
        "open the install link, and add the bot to your server."
    )
    host = "discord.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username of the bot, from ``GET /users/@me``."""
        client = DiscordClient(cls.host, settings.api_key.get_secret_value())
        try:
            bot = await client.request("GET", "/users/@me")
        except DiscordError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the token.
            logger.warning("Druks could not reach Discord: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Discord. Try again.") from error
        return {"username": bot["username"]}

    @classmethod
    async def get_client(cls) -> DiscordClient:
        """The Discord calls of the bot whose token the card holds."""
        return DiscordClient(cls.host, (await cls.get()).secrets["api_key"])
