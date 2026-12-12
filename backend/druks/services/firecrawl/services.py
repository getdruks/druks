import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import FirecrawlClient
from .exceptions import FirecrawlError

logger = logging.getLogger(__name__)


class Firecrawl(Service):
    """The installation's Firecrawl team. Its API key acts for the whole team, and each scrape,
    map and crawl spends the credits of the team."""

    description = (
        "An API key of your Firecrawl team. In the Firecrawl dashboard, open "
        "[API Keys](https://www.firecrawl.dev/app/api-keys) and create a key for Druks. A "
        "Firecrawl key has no permissions: it acts for the whole team, and each scrape, map "
        "and crawl spends the credits of the team. Paste the key as the API key here."
    )
    host = "api.firecrawl.dev"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the key with ``GET /v2/team/credit-usage``. Firecrawl names no team, so the
        card keeps no fact."""
        client = FirecrawlClient(cls.host, settings.api_key.get_secret_value())
        try:
            await client.request("GET", "/v2/team/credit-usage")
        except FirecrawlError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API key.
            logger.warning("Druks could not reach Firecrawl: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Firecrawl. Try again.") from error
        return {}

    @classmethod
    async def get_client(cls) -> FirecrawlClient:
        """The Firecrawl calls of the team whose API key the card holds."""
        return FirecrawlClient(cls.host, (await cls.get()).secrets["api_key"])
