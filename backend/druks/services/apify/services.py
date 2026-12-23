from pydantic import BaseModel

from druks.services import Service, auth

from .client import ApifyClient


class Apify(Service):
    """The installation's Apify account. Its API token runs each Actor and reads each dataset
    that the permissions of the token reach."""

    description = "Runs Apify Actors and reads their results."
    docs = "https://docs.druks.ai/services/apify#connect-an-api-token"
    host = "api.apify.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username of the account of the token, from ``GET /v2/users/me``."""
        client = ApifyClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            user = await client.request("GET", "/v2/users/me")
        # Apify tells a token with limited permissions less about its account.
        return {"username": user.get("username", "")}

    @classmethod
    async def get_client(cls) -> ApifyClient:
        """The Apify calls of the API token that the card holds."""
        return ApifyClient(cls.host, (await cls.get()).secrets["api_key"])
