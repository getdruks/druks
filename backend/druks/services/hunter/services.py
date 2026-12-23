from pydantic import BaseModel

from druks.services import Service, auth

from .client import HunterClient


class Hunter(Service):
    """The installation's Hunter account. Its API key reaches each endpoint of the Hunter API
    as the user who made it, and each search and verification spends the credits of the
    user's team."""

    description = "Finds and verifies business email addresses with Hunter."
    docs = "https://docs.druks.ai/services/hunter#connect-an-api-key"
    host = "api.hunter.io"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="x-api-key")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The email of the user of the API key and the name of the plan, from
        ``GET /account``, which costs no credits."""
        client = HunterClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            account = await client.request("GET", "/account")
        return {"email": account["email"], "plan_name": account["plan_name"]}

    @classmethod
    async def get_client(cls) -> HunterClient:
        """The Hunter calls of the API key that the card holds."""
        return HunterClient(cls.host, (await cls.get()).secrets["api_key"])
