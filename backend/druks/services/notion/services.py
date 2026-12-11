import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import NotionClient
from .exceptions import NotionError

logger = logging.getLogger(__name__)


class Notion(Service):
    """The installation's Notion connection. Its API token reaches each page and data source
    that the workspace shares with the connection, with each capability of the connection."""

    description = (
        "An internal connection of your Notion workspace. A workspace owner creates it in "
        "Notion's [Developer portal](https://app.notion.com/developers/connections). On its "
        "Configuration tab, pick the capabilities that your apps need: Read content, Update "
        "content and Insert content. Share each page and database that an app uses with the "
        "connection: in Notion, click ••• at the top right of the page, then Add connections. "
        "Paste the API token from the Configuration tab as the API key here."
    )
    host = "api.notion.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the workspace of the connection, from ``GET /v1/users/me``."""
        client = NotionClient(cls.host, settings.api_key.get_secret_value())
        try:
            bot_user = await client.request("GET", "/v1/users/me")
        except NotionError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API token.
            logger.warning("Druks could not reach Notion: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Notion. Try again.") from error
        # Notion can answer with no name of the workspace, and the card shows a fact as text.
        return {"workspace_name": bot_user["bot"]["workspace_name"] or ""}

    @classmethod
    async def get_client(cls) -> NotionClient:
        """The Notion calls of the connection whose API token the card holds."""
        return NotionClient(cls.host, (await cls.get()).secrets["api_key"])
