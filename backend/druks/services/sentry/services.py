import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import SentryClient
from .exceptions import SentryError

logger = logging.getLogger(__name__)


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
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The slugs of the organizations that the token reaches, from
        ``GET /api/0/organizations/``."""
        client = SentryClient(cls.host, settings.api_key.get_secret_value())
        try:
            organizations = await client.list_results("/organizations/")
        except SentryError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API token.
            logger.warning("Druks could not reach Sentry: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Sentry. Try again.") from error
        return {"organizations": ", ".join(organization["slug"] for organization in organizations)}

    @classmethod
    async def get_client(cls) -> SentryClient:
        """The Sentry calls of the API token that the card holds."""
        return SentryClient(cls.host, (await cls.get()).secrets["api_key"])
