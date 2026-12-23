from pydantic import BaseModel

from druks.services import Service, auth

from .client import AirtableClient


class Airtable(Service):
    """The installation's Airtable token. It acts as the person who made it, in each base that
    it reaches, with each of its scopes."""

    description = "Reads and writes records in your Airtable bases."
    docs = "https://docs.druks.ai/services/airtable#connect-a-personal-access-token"
    host = "api.airtable.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the token with ``GET /v0/meta/whoami``, which needs no scope."""
        client = AirtableClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            await client.request("GET", "/v0/meta/whoami")
        return {}

    @classmethod
    async def get_client(cls) -> AirtableClient:
        """The Airtable calls of the personal access token that the card holds."""
        return AirtableClient(cls.host, (await cls.get()).secrets["api_key"])
