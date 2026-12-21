import logging

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth

from .client import ResendClient
from .exceptions import ResendError

logger = logging.getLogger(__name__)


class Resend(Service):
    """The installation's Resend team. Its API key sends email, and a key with full access also
    makes each other call of Resend's API."""

    description = (
        "An API key of your Resend team. On the [Domains](https://resend.com/domains) page of "
        "Resend, add the domain that your apps send from, and verify it. On the "
        "[API keys](https://resend.com/api-keys) page, create a key with the permission "
        "Sending access, and restrict it to that domain. Choose Full access only when an app "
        "makes other calls than a send. Paste the key as the API key here. To receive the "
        "delivery events of Resend, add a webhook on the "
        "[Webhooks](https://resend.com/webhooks) page, and paste its signing secret here."
    )
    host = "api.resend.com"
    reads_outside_content = True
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
