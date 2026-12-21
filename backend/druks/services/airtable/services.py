from pydantic import BaseModel

from druks.services import Service, auth

from .client import AirtableClient


class Airtable(Service):
    """The installation's Airtable token. It acts as the person who made it, in each base that
    it reaches, with each of its scopes."""

    description = (
        "A personal access token of an Airtable account. Create it in Airtable's "
        "[developer hub](https://airtable.com/create/tokens). Add the scope "
        "data.records:read to read records, and schema.bases:read only when an app reads "
        "the bases and their tables. Add data.records:write only when an app creates or "
        "updates records. Under Access, add only the bases that your apps use. Paste the "
        "token as the API key here. The token acts as the person who made it, with that "
        "person's permission in each base."
    )
    host = "api.airtable.com"
    reads_outside_content = True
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
