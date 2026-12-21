from pydantic import BaseModel

from druks.services import Service, auth

from .client import TavilyClient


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
    reads_outside_content = True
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
