import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import AttioClient
from .exceptions import AttioError

logger = logging.getLogger(__name__)


class Attio(Service):
    """The installation's Attio workspace. Its access token acts as the whole workspace, with
    each scope of the token."""

    description = (
        "An access token of your Attio workspace. A workspace admin creates it in Attio: "
        "Workspace settings, then Developers, then + New access token. Give it the scopes "
        "that your apps need: record_permission:read and object_configuration:read to find "
        "records, list_entry:read-write and list_configuration:read to add records to a list, "
        "and note:read-write to add notes. Give it record_permission:read-write in place of "
        "record_permission:read only when an app makes or changes records. Paste the access "
        "token as the API key here."
    )
    host = "api.attio.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the workspace of the access token, from ``GET /v2/self``."""
        client = AttioClient(cls.host, settings.api_key.get_secret_value())
        try:
            token = await client.request("GET", "/v2/self")
        except AttioError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the access token.
            logger.warning("Druks could not reach Attio: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Attio. Try again.") from error
        # Attio answers an unknown, a revoked or a deleted token with HTTP 200.
        if not token["active"]:
            raise ServiceConnectError(
                "Attio does not know this access token. Paste an access token of your workspace."
            )
        return {"workspace_name": token["workspace_name"]}

    @classmethod
    async def get_client(cls) -> AttioClient:
        """The Attio calls of the access token that the card holds."""
        return AttioClient(cls.host, (await cls.get()).secrets["api_key"])
