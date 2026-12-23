from pydantic import BaseModel

from druks.services import Service, auth

from .client import ApolloClient


class Apollo(Service):
    """The installation's Apollo workspace. Its API key calls each endpoint that the key names,
    as the longest-standing active admin of the workspace. Its enrichments and company
    searches spend Apollo credits."""

    description = "Finds and enriches business contacts and companies in Apollo."
    docs = "https://docs.druks.ai/services/apollo#connect-an-api-key"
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
