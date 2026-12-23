from pydantic import BaseModel

from druks.services import Service, auth

from .client import SentryClient


class Sentry(Service):
    """The installation's Sentry connection. The token of an internal integration reaches each
    project of its organization, with each permission of the integration."""

    description = "Reads and updates issues in Sentry."
    docs = "https://docs.druks.ai/services/sentry#connect-an-internal-integration"
    host = "sentry.io"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The slugs of the organizations that the token reaches, from
        ``GET /api/0/organizations/``."""
        client = SentryClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            organizations = await client.list_results("/organizations/")
        return {"organizations": ", ".join(organization["slug"] for organization in organizations)}

    @classmethod
    async def get_client(cls) -> SentryClient:
        """The Sentry calls of the API token that the card holds."""
        return SentryClient(cls.host, (await cls.get()).secrets["api_key"])
