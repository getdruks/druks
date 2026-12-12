import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import TavilyClient
from .exceptions import TavilyError

logger = logging.getLogger(__name__)


class Tavily(Service):
    """The installation's Tavily API key. It reaches each endpoint of the Tavily API, and each
    of its requests spends the credits of its account."""

    description = (
        "An API key of your Tavily account. In the API Keys section of the "
        "[Tavily dashboard](https://app.tavily.com/home), add a key for Druks, and set a "
        "monthly limit on its credits. Tavily gives a key no permissions: the key reaches each "
        "endpoint of the Tavily API, and spends the credits of the account up to the limits of "
        "the key and the plan. Paste the key as the API key here."
    )
    host = "api.tavily.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The plan of the account of the key, from ``GET /usage``."""
        client = TavilyClient(cls.host, settings.api_key.get_secret_value())
        try:
            usage = await client.request("GET", "/usage")
        except TavilyError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API key.
            logger.warning("Druks could not reach Tavily: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Tavily. Try again.") from error
        return {"plan": usage["account"]["current_plan"]}

    @classmethod
    async def get_client(cls) -> TavilyClient:
        """The Tavily calls of the API key that the card holds."""
        return TavilyClient(cls.host, (await cls.get()).secrets["api_key"])
