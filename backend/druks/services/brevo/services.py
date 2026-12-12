import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import BrevoClient
from .exceptions import BrevoError

logger = logging.getLogger(__name__)


class Brevo(Service):
    """The installation's Brevo account. Its API key acts on the whole account, with each
    permission of the key."""

    description = (
        "An API key of your Brevo account. On the "
        "[API keys](https://app.brevo.com/settings/keys/api) page of Brevo, click Generate a "
        "new API key, and choose Restricted access. Give the key Read on Account, which Druks "
        "reads to check the key. Give it All on Contacts when an app makes or changes "
        "contacts, or Read when an app only reads them. Give it All on Transactional email "
        "when an app sends email. Brevo sends only from a sender that you added and verified "
        "in Brevo. Paste the key as the API key here."
    )
    host = "api.brevo.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the company and the login email of the account, from
        ``GET /v3/account``."""
        client = BrevoClient(cls.host, settings.api_key.get_secret_value())
        try:
            account = await client.request("GET", "/v3/account")
        except BrevoError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API key.
            logger.warning("Druks could not reach Brevo: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Brevo. Try again.") from error
        return {"company_name": account["companyName"], "email": account["email"]}

    @classmethod
    async def get_client(cls) -> BrevoClient:
        """The Brevo calls of the API key that the card holds."""
        return BrevoClient(cls.host, (await cls.get()).secrets["api_key"])
