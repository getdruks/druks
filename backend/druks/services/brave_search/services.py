from pydantic import BaseModel

from druks.services import Service, auth

from .client import BraveSearchClient


class BraveSearch(Service):
    """The installation's Brave Search API key. It reaches each endpoint of the plan of the key,
    and Brave bills each successful request of the key to that plan."""

    description = "Searches the web with Brave Search."
    docs = "https://docs.druks.ai/services/brave-search#connect-an-api-key"
    host = "api.search.brave.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="x-subscription-token")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the key with a web search for one result. Brave names no account in its answer,
        so the card keeps no fact."""
        client = BraveSearchClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            await client.search("Brave Search", {"count": 1})
        return {}

    @classmethod
    async def get_client(cls) -> BraveSearchClient:
        """The Brave Search calls of the API key that the card holds."""
        return BraveSearchClient(cls.host, (await cls.get()).secrets["api_key"])
