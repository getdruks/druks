import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import PostmarkClient
from .exceptions import PostmarkError

logger = logging.getLogger(__name__)


class Postmark(Service):
    """The installation's Postmark server. Its server API token sends email through each
    message stream of the server, and makes each other call of the server."""

    description = (
        "A Server API token of the Postmark server that your apps send from. Create a server "
        "for Druks in Postmark, or open one. A Sandbox server accepts each email and delivers "
        "none, so use one to test. On the Sender Signatures page, confirm the address or "
        "verify the domain that your apps send from. On the API Tokens tab of the server, "
        "copy a Server API token, and paste it as the API key here. Do not paste the Account "
        "API token."
    )
    host = "api.postmarkapp.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the server of the token, and its delivery type, ``Live`` or
        ``Sandbox``, from ``GET /server``."""
        client = PostmarkClient(cls.host, settings.api_key.get_secret_value())
        try:
            server = await client.request("GET", "/server")
        except PostmarkError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the token.
            logger.warning("Druks could not reach Postmark: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Postmark. Try again.") from error
        # The answer also lists the API tokens of the server, and the card keeps none of them.
        return {"server_name": server["Name"], "delivery_type": server["DeliveryType"]}

    @classmethod
    async def get_client(cls) -> PostmarkClient:
        """The Postmark calls of the server API token that the card holds."""
        return PostmarkClient(cls.host, (await cls.get()).secrets["api_key"])
