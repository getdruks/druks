from pydantic import BaseModel

from druks.services import Service, auth

from .client import WebflowClient


class Webflow(Service):
    """The installation's Webflow site. Its site token reaches the one site that it was made
    for, with each scope of the token, in each collection of the site."""

    description = "Writes and publishes CMS items on your Webflow site."
    docs = "https://docs.druks.ai/services/webflow#connect-a-site-token"
    host = "api.webflow.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The names of the sites that the token reaches, from ``GET /v2/sites``. A site token
        reaches one site."""
        client = WebflowClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            sites = await client.list_sites()
        return {"sites": ", ".join(site["displayName"] for site in sites)}

    @classmethod
    async def get_client(cls) -> WebflowClient:
        """The Webflow calls of the site token that the card holds."""
        return WebflowClient(cls.host, (await cls.get()).secrets["api_key"])
