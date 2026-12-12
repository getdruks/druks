import logging

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth

from .client import CalendlyClient
from .exceptions import CalendlyError

logger = logging.getLogger(__name__)


class Calendly(Service):
    """The installation's Calendly user. Its personal access token acts as that user, with
    each scope of the token. The token of an admin of an organization also reaches the
    scheduled events and the webhook subscriptions of the whole organization."""

    description = (
        "A personal access token of a Calendly user. In Calendly, open the Profile menu, then "
        "Developer, then [Personal access tokens]"
        "(https://calendly.com/app/developer?tab=personal_access_tokens), and click Create "
        "personal access token. Select the scope users:read, which Druks checks the token "
        "with, and the scopes that your apps need: event_types:read, scheduled_events:read, "
        "scheduling_links:write and webhooks:write. The token of an organization admin also "
        "reaches the events of each member. Paste the token as the API key here, and make up "
        "a webhook signing key, such as the output of `openssl rand -hex 32`."
    )
    host = "api.calendly.com"
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            title="Webhook signing key",
            description=(
                "A secret that you make up. Druks gives it to each webhook subscription that "
                "an app creates, and refuses each delivery to /_external/calendly/events/ "
                "that it did not sign."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The email of the Calendly user of the token, from ``GET /users/me``."""
        client = CalendlyClient(
            cls.host,
            settings.api_key.get_secret_value(),
            settings.webhook_secret.get_secret_value(),
        )
        try:
            user = await client.get_current_user()
        except CalendlyError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the token.
            logger.warning("Druks could not reach Calendly: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Calendly. Try again.") from error
        return {"email": user["email"]}

    @classmethod
    async def get_client(cls) -> CalendlyClient:
        """The Calendly calls of the personal access token that the card holds."""
        row = await cls.get()
        return CalendlyClient(cls.host, row.secrets["api_key"], row.secrets["webhook_secret"])
