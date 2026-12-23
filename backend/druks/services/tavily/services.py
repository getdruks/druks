from pydantic import BaseModel

from druks.services import Service, auth

from .client import TavilyClient


class Tavily(Service):
    """The installation's Tavily API key. It reaches each endpoint of the Tavily API, and each
    of its requests spends the credits of its account."""

    description = "Searches the web and reads pages with Tavily."
    docs = "https://docs.druks.ai/services/tavily#connect-an-api-key"
    host = "api.tavily.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The plan of the account of the key, from ``GET /usage``."""
        client = TavilyClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            usage = await client.request("GET", "/usage")
        return {"plan": usage["account"]["current_plan"]}

    @classmethod
    async def get_client(cls) -> TavilyClient:
        """The Tavily calls of the API key that the card holds."""
        return TavilyClient(cls.host, (await cls.get()).secrets["api_key"])
