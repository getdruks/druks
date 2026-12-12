import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import IntercomClient
from .exceptions import IntercomError

logger = logging.getLogger(__name__)


class Intercom(Service):
    """The installation's Intercom app. Its access token acts with each permission of the
    app, on each conversation that the teammate who installed the app can open."""

    description = (
        "An app of your Intercom workspace. A teammate creates it in Intercom's "
        "[Developer Hub](https://app.intercom.com/a/apps/_/developer-hub): under Your apps, "
        "click New app, and pick the workspace. On the Authentication page of the app, give "
        "the access token only the permissions Read one admin, Read conversations and Read "
        "one user and one company. Add Write conversations only when an app replies to "
        "conversations or adds notes. Paste the access token from the Authentication page "
        "as the API key here. The token reaches only the conversations that the teammate "
        "who installed the app can open."
    )
    # The host of Intercom's US region. Intercom tries to route a request on it to the region
    # of the workspace.
    host = "api.intercom.io"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name and the region of the workspace of the access token, from ``GET /me``."""
        client = IntercomClient(cls.host, settings.api_key.get_secret_value())
        try:
            admin = await client.request("GET", "/me")
        except IntercomError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the access token.
            logger.warning("Druks could not reach Intercom: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Intercom. Try again.") from error
        return {"workspace_name": admin["app"]["name"], "region": admin["app"]["region"]}

    @classmethod
    async def get_client(cls) -> IntercomClient:
        """The Intercom calls of the app whose access token the card holds."""
        return IntercomClient(cls.host, (await cls.get()).secrets["api_key"])
