import logging

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth

from .client import CalComClient
from .exceptions import CalComError

logger = logging.getLogger(__name__)


class CalCom(Service):
    """The installation's Cal.com account. Its API key acts as the person who created it, on
    each event type and booking that the person can manage."""

    title = "Cal.com"
    description = (
        "An API key of the Cal.com account whose event types your apps book. Sign in to "
        "Cal.com as that person. In Settings → Developer → API keys, click New, and pick an "
        "expiration date. The key acts as the person, with each permission of the person. "
        "Cal.com refuses an expired key, so paste a new key here before that date. In an "
        "organization that restricts API keys by role, the role of the person needs the "
        "permission Use API keys. Paste the key as the API key here."
    )
    host = "api.cal.com"
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook secret",
            description=(
                "The secret of the Cal.com webhook that sends bookings to "
                "/_external/cal_com/events/ of Druks. Leave it empty when Cal.com sends none."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username and the email of the account of the API key, from ``GET /v2/me``."""
        client = CalComClient(cls.host, settings.api_key.get_secret_value())
        try:
            account = await client.request("GET", "/v2/me")
        except CalComError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API key.
            logger.warning("Druks could not reach Cal.com: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Cal.com. Try again.") from error
        return {"username": account["username"], "email": account["email"]}

    @classmethod
    async def get_client(cls) -> CalComClient:
        """The Cal.com calls of the API key that the card holds."""
        return CalComClient(cls.host, (await cls.get()).secrets["api_key"])
