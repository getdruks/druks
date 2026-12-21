from pydantic import BaseModel

from druks.services import Service, auth

from .client import BraveSearchClient


class BraveSearch(Service):
    """The installation's Brave Search API key. It reaches each endpoint of the plan of the key,
    and Brave bills each successful request of the key to that plan."""

    description = (
        "An API key of the Search plan of your Brave Search API account. On the "
        "[API Keys](https://api-dashboard.search.brave.com/app/keys) page of the dashboard, "
        "click Add API Key, and name the key for Druks. Brave gives a key no permissions: the "
        "key reaches each endpoint of its plan, and Brave bills each successful request to the "
        "plan. Set a monthly limit on the plan under "
        "[Usage limits](https://api-dashboard.search.brave.com/app/subscriptions/usage-limits). "
        "Druks checks the key with one search, which Brave bills as one request. Paste the key "
        "as the API key here."
    )
    host = "api.search.brave.com"
    reads_outside_content = True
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
