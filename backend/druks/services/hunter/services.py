from pydantic import BaseModel

from druks.services import Service, auth

from .client import HunterClient


class Hunter(Service):
    """The installation's Hunter account. Its API key reaches each endpoint of the Hunter API
    as the user who made it, and each search and verification spends the credits of the
    user's team."""

    description = (
        "An API key of a Hunter user. Sign in to Hunter as the user whose credits your apps "
        "spend, open the [API keys](https://hunter.io/api-keys) page, and create a key for "
        "Druks. Hunter gives a key no permissions: the key reaches each endpoint of the Hunter "
        "API, and spends the credits of the team. A domain search costs 1 credit for each 10 "
        "addresses that it returns, a found email 1 credit, and a verification 0.5 credit. "
        "The Free plan includes 50 credits a month. Paste the key as the API key here."
    )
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
