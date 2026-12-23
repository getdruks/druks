from pydantic import BaseModel

from druks.services import Service, auth

from .client import IntercomClient


class Intercom(Service):
    """The installation's Intercom app. Its access token acts with each permission of the
    app, on each conversation that the teammate who installed the app can open."""

    description = "Reads and answers conversations in Intercom."
    docs = "https://docs.druks.ai/services/intercom#connect-an-intercom-app"
    # The host of Intercom's US region. Intercom tries to route a request on it to the region
    # of the workspace.
    host = "api.intercom.io"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name and the region of the workspace of the access token, from ``GET /me``."""
        client = IntercomClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            admin = await client.request("GET", "/me")
        return {"workspace_name": admin["app"]["name"], "region": admin["app"]["region"]}

    @classmethod
    async def get_client(cls) -> IntercomClient:
        """The Intercom calls of the app whose access token the card holds."""
        return IntercomClient(cls.host, (await cls.get()).secrets["api_key"])
