import httpx
from pydantic import BaseModel

from druks.services import Connection, Service, auth
from druks.services.base import BearerAuth
from druks.services.exceptions import (
    OauthExchangeError,
    ServiceConnectError,
    ServiceNotConnectedError,
)

from .client import NOTION_VERSION, NotionClient


class Notion(Service):
    """The installation's Notion connection. With the client of a public connection on the
    card, each person signs in and selects the pages that Druks reaches for them. With the
    API token of an internal connection, the token reaches each page and data source that
    the workspace shares with the connection."""

    description = "Reads and writes pages and databases in Notion."
    docs = "https://docs.druks.ai/services/notion#connect-a-public-connection"
    host = "api.notion.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()
        sign_in = auth.SignIn(
            authorization_endpoint="https://api.notion.com/v1/oauth/authorize",
            token_endpoint="https://api.notion.com/v1/oauth/token",
            basic_auth=True,
            extra_authorize_params={"owner": "user"},
            identity_key="subject",
            # Notion gives each token all the capabilities of the connection.
            supports_narrow_tokens=False,
        )

        @classmethod
        async def post_token(
            cls,
            http: httpx.AsyncClient,
            token_endpoint: str,
            data: dict,
            *,
            client_id: str,
            client_secret: str,
            basic_auth: bool,
            headers: dict[str, str],
        ) -> httpx.Response:
            """Notion takes the code or refresh token as JSON and the client as HTTP Basic."""
            body = {"grant_type": data["grant_type"]}

            if data["grant_type"] == "refresh_token":
                body["refresh_token"] = data["refresh_token"]
            else:
                body["code"] = data["code"]
                body["redirect_uri"] = data["redirect_uri"]
            return await http.post(
                token_endpoint,
                json=body,
                auth=(client_id, client_secret),
                headers={**headers, "Notion-Version": NOTION_VERSION},
                follow_redirects=False,
            )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The sign-in, from ``GET /v1/users/me``. The subject is the workspace with the
            user who signed in, so one person can sign in to more than one workspace."""
            try:
                bot = await cls.service._get_bot(access_token)
            except ServiceConnectError as error:
                # The page ends the reason with a full stop.
                reason = str(error).rstrip(".")
                raise OauthExchangeError(cls.service.slug, reason, context={}) from error
            workspace_id = bot.get("workspace_id")
            user = bot.get("owner", {}).get("user")

            if not workspace_id or not user or not user.get("id"):
                raise OauthExchangeError(
                    cls.service.slug, "Notion did not identify the workspace or user", context={}
                )
            member = user.get("name") or user["id"]
            workspace = bot.get("workspace_name") or workspace_id
            return {
                "subject": f"{workspace_id}:{user['id']}",
                "login": f"{member} ({workspace})",
            }

    @classmethod
    async def _get_bot(cls, token: str) -> dict:
        """What ``GET /v1/users/me`` says about the connection of ``token``: its workspace
        and its owner."""
        client = NotionClient(cls.host, BearerAuth(token))
        with client.connecting():
            account = await client.request("GET", "/v1/users/me")
        return account["bot"]

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the workspace of the internal connection, from ``GET /v1/users/me``.
        The card of a public connection holds no token to ask with."""
        if not settings.api_key:
            return {}
        bot = await cls._get_bot(settings.api_key.get_secret_value())
        # Notion can answer with no name of the workspace.
        if bot["workspace_name"]:
            return {"workspace_name": bot["workspace_name"]}
        return {}

    @classmethod
    async def get_client(cls, connection: Connection | None = None) -> NotionClient:
        """The Notion calls of the sign-in ``connection``, or of the shared token of the card."""
        if connection:
            return NotionClient(cls.host, await connection.get_auth())
        token = (await cls.get()).secrets.get("api_key")

        if not token:
            raise ServiceNotConnectedError(
                cls.slug,
                f"{cls.title} holds no API key on this Druks. "
                "Give the step 'access' and say who it acts as.",
            )
        return NotionClient(cls.host, BearerAuth(token))
