from pydantic import BaseModel

from druks.services import Service, auth

from .client import PeopleDataLabsClient


class PeopleDataLabs(Service):
    """The installation's People Data Labs API key. It reaches each API that the plan of its
    account includes, and each match spends a credit of the account."""

    description = "Enriches people and companies with People Data Labs."
    docs = "https://docs.druks.ai/services/people-data-labs#connect-an-api-key"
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
