from pydantic import BaseModel

from druks.services import Service, auth

from .client import ReplicateClient


class Replicate(Service):
    """The installation's Replicate account. Its API token runs models as the user or the
    organization of the account, and Replicate bills the predictions to that account."""

    description = "Runs models on Replicate."
    docs = "https://docs.druks.ai/services/replicate#connect-an-api-token"
    host = "api.replicate.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username of the account of the token, and whether the account is a user or an
        organization, from ``GET /v1/account``."""
        client = ReplicateClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            account = await client.request("GET", "/account")
        return {"username": account["username"], "account_type": account["type"]}

    @classmethod
    async def get_client(cls) -> ReplicateClient:
        """The Replicate calls of the API token that the card holds."""
        return ReplicateClient(cls.host, (await cls.get()).secrets["api_key"])
