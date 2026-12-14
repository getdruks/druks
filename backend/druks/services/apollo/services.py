from pydantic import BaseModel

from druks.services import Service, auth

from .client import ApolloClient


class Apollo(Service):
    """The installation's Apollo workspace. Its API key calls each endpoint that the key names,
    as the longest-standing active admin of the workspace. Its enrichments and company
    searches spend Apollo credits."""

    description = (
        "An API key of your Apollo workspace. In Apollo, open Settings → Integrations → "
        "[API Keys](https://developer.apollo.io/#/keys), and click Create new key. Leave Set as "
        "master key off, and select api/v1/users/api_profile, which Druks checks the key with. "
        "Select the endpoints that your apps call: api/v1/mixed_people/api_search, "
        "api/v1/mixed_companies/search, api/v1/people/match and api/v1/organizations/enrich. "
        "Choose Private as the integration type. Each request of the key acts as the "
        "longest-standing active admin of the workspace. Its enrichments and company searches "
        "spend Apollo credits. Paste the key as the API key here."
    )
    host = "api.apollo.io"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="x-api-key")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The email of the user that the key acts as, from ``GET /users/api_profile``."""
        client = ApolloClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            profile = await client.request("GET", "/users/api_profile")
        return {"email": profile["email"]}

    @classmethod
    async def get_client(cls) -> ApolloClient:
        """The Apollo calls of the API key that the card holds."""
        return ApolloClient(cls.host, (await cls.get()).secrets["api_key"])
