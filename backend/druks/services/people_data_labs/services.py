from pydantic import BaseModel

from druks.services import Service, auth

from .client import PeopleDataLabsClient


class PeopleDataLabs(Service):
    """The installation's People Data Labs API key. It reaches each API that the plan of its
    account includes, and each match spends a credit of the account."""

    description = (
        "An API key of your People Data Labs account. Sign in to the "
        "[API Dashboard](https://dashboard.peopledatalabs.com/api-keys), and click Account, "
        "then API Keys. Copy the active key, or click Create New Key to make a key for Druks. "
        "People Data Labs documents no permissions for a key: the key reaches each API that "
        "the plan of the account includes, and each match spends a credit of the account. The "
        "plan and the contract of the account set which fields an answer holds, the credits "
        "and the rate limits. Paste the key as the API key here."
    )
    host = "api.peopledatalabs.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="x-api-key")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the key with ``GET /v5/autocomplete``, which spends no credits. People Data
        Labs names no account in its answers, so the card keeps no fact."""
        client = PeopleDataLabsClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            await client.request(
                "GET", "/autocomplete", params={"field": "country", "text": "united", "size": 1}
            )
        return {}

    @classmethod
    async def get_client(cls) -> PeopleDataLabsClient:
        """The People Data Labs calls of the API key that the card holds."""
        return PeopleDataLabsClient(cls.host, (await cls.get()).secrets["api_key"])
