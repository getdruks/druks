from pydantic import BaseModel

from druks.services import Service, auth

from .client import FirecrawlClient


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
    reads_outside_content = True
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the key with ``GET /v2/team/credit-usage``. Firecrawl names no team, so the
        card keeps no fact."""
        client = FirecrawlClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            await client.request("GET", "/v2/team/credit-usage")
        return {}

    @classmethod
    async def get_client(cls) -> FirecrawlClient:
        """The Firecrawl calls of the team whose API key the card holds."""
        return FirecrawlClient(cls.host, (await cls.get()).secrets["api_key"])
