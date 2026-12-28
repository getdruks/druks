import logging

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth
from druks.services.exceptions import ServiceStoppedError

from .client import ResendClient
from .exceptions import ResendError

logger = logging.getLogger(__name__)


class Resend(Service):
    """The installation's Resend team. Its API key sends email, and a key with full access also
    makes each other call of Resend's API."""

    description = "Sends email through Resend."
    docs = "https://docs.druks.ai/services/resend#connect-an-api-key"
    host = "api.resend.com"
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook signing secret",
            description=(
                "The signing secret of the Resend webhook that sends events to "
                "/_external/resend/events/ of Druks. Leave it empty when Resend sends none."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The permission of the API key, from ``GET /domains``. Resend answers it only for a
        key with full access."""
        client = ResendClient(cls.host, settings.api_key.get_secret_value())
        try:
            await client.request("GET", "/domains", params={"limit": 1})
        except ResendError as error:
            # Resend refuses each call but a send to a key with sending access.
            if (error.status_code, error.name) == (401, "restricted_api_key"):
                return {"permission": "sending_access"}
            # Resend answers a key that it does not know with 400, and a key that is off with 403.
            if error.status_code in (400, 401, 403):
                raise ServiceStoppedError(str(error)) from error
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API key.
            logger.warning("Druks could not reach Resend: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Resend. Try again.") from error
        return {"permission": "full_access"}

    @classmethod
    async def get_client(cls) -> ResendClient:
        """The Resend calls of the API key that the card holds."""
        return ResendClient(cls.host, (await cls.get()).secrets["api_key"])
