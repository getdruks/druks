import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import ClickupClient
from .exceptions import ClickupError

logger = logging.getLogger(__name__)


class Clickup(Service):
    """The installation's ClickUp token. It acts as the person who made it, in each workspace
    of that person, with that person's permissions."""

    title = "ClickUp"
    description = (
        "A personal API token of a ClickUp account. Sign in to ClickUp as the person that your "
        "apps act as. Click the avatar at the upper right, then Settings, then Apps. Under API "
        "Token, click Generate, then Copy. The token acts as that person, in each workspace of "
        "the person, with each permission of the person. ClickUp gives no token with less, so "
        "pick a person who reaches only the lists that your apps use. Paste the token as the "
        "API key here."
    )
    host = "api.clickup.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username and the email of the person of the token, from ``GET /api/v2/user``."""
        client = ClickupClient(cls.host, settings.api_key.get_secret_value())
        try:
            answer = await client.request("GET", "/user")
        except ClickupError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the token.
            logger.warning("Druks could not reach ClickUp: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach ClickUp. Try again.") from error
        return {"username": answer["user"]["username"], "email": answer["user"]["email"]}

    @classmethod
    async def get_client(cls) -> ClickupClient:
        """The ClickUp calls of the personal API token that the card holds."""
        return ClickupClient(cls.host, (await cls.get()).secrets["api_key"])
