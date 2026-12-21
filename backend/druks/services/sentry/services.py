from pydantic import BaseModel

from druks.services import Service, auth

from .client import SentryClient


class Sentry(Service):
    """The installation's Sentry connection. The token of an internal integration reaches each
    project of its organization, with each permission of the integration."""

    description = (
        "An internal integration of your Sentry organization. An owner or a manager of the "
        "organization creates it in Sentry, under Settings → Custom Integrations. Under "
        "Permissions, give it Read on Organization and Read on Issue & Event. Give it Read & "
        "Write on Issue & Event only when an app resolves or changes issues. Save it, and "
        "paste its token as the API key here. A DSN is not an API key."
    )
    host = "sentry.io"
    reads_outside_content = True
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
