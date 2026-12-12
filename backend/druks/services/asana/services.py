import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import AsanaClient
from .exceptions import AsanaError

logger = logging.getLogger(__name__)


class Asana(Service):
    """The installation's Asana user. Its personal access token acts as that user, with each
    permission of the user, in each workspace of the user."""

    description = (
        "A personal access token of an Asana user. The token acts as that user, with each "
        "permission of the user, in each workspace of the user. A project ID does not narrow "
        "it. So make an Asana user for your apps, and add it only to the projects that your "
        "apps use. Sign in to Asana as that user, open the "
        "[developer console](https://app.asana.com/0/my-apps), click + Create new token, and "
        "name the token. Paste the token as the API key here."
    )
    host = "app.asana.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The email of the user of the token and the names of the user's workspaces, from
        ``GET /users/me``."""
        client = AsanaClient(cls.host, settings.api_key.get_secret_value())
        try:
            answer = await client.request(
                "GET", "/users/me", params={"opt_fields": "email,workspaces.name"}
            )
        except AsanaError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the token.
            logger.warning("Druks could not reach Asana: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Asana. Try again.") from error
        user = answer["data"]
        return {
            "email": user["email"],
            "workspaces": ", ".join(workspace["name"] for workspace in user["workspaces"]),
        }

    @classmethod
    async def get_client(cls) -> AsanaClient:
        """The Asana calls of the personal access token that the card holds."""
        return AsanaClient(cls.host, (await cls.get()).secrets["api_key"])
