import functools
import json
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import httpx
from microsoft_teams.api import ApiClient
from microsoft_teams.common import ClientOptions

from druks.models import Base
from druks.redis import get_client
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.client import ServiceClient
from druks.services.microsoft import MicrosoftError, MicrosoftOauth
from druks.services.microsoft.services import GRAPH_SCOPE_PREFIX

from .client import MicrosoftTeamsClient

# The scope of each token that the app registration gets for itself.
APP_SCOPES = {
    "bot": "https://api.botframework.com/.default",
    "graph": f"{GRAPH_SCOPE_PREFIX}.default",
}
# Teams names the address of its API in each message. Microsoft gives this one for a bot
# that has no message to read it from.
SERVICE_URL = "https://smba.trafficmanager.net/teams/"
SERVICE_URL_KEY = "msteams:service_url"


class MicrosoftTeams(MicrosoftOauth):
    description = (
        "A Microsoft Entra app registration that people sign in to their Microsoft Teams "
        "channels through. In the Microsoft Entra admin center, register an app for the "
        "accounts in this organizational directory only. Add the platform Web with the "
        "redirect URI: the address of this dashboard, then /api/oauth/callback. Under API "
        "permissions, add the delegated Microsoft Graph permissions User.Read, "
        "offline_access, Team.ReadBasic.All, Channel.ReadBasic.All and ChannelMessage.Send. "
        "Add ChannelMessage.Read.All only when an app reads messages. It needs admin consent: "
        "an admin grants it for the tenant on the same page. Add a client secret. Paste the "
        "Directory (tenant) ID, the Application (client) ID and the secret here. Each token "
        "of a sign-in holds each Teams permission that the person consented to, so use this "
        "app registration for this card only, not for another Microsoft card. The Druks bot "
        "in Teams uses it too: see Set up the Microsoft Teams bot in the docs."
    )
    host = "graph.microsoft.com"
    reads_outside_content = True
    required = False

    class Authentication(MicrosoftOauth.Authentication):
        # Each name lists teams and channels, so an app that only posts does not ask for
        # ChannelMessage.Read.All, which needs admin consent.
        sign_in = replace(
            MicrosoftOauth.Authentication.sign_in,
            access={
                "read": ("Team.ReadBasic.All", "Channel.ReadBasic.All", "ChannelMessage.Read.All"),
                "send": ("Team.ReadBasic.All", "Channel.ReadBasic.All", "ChannelMessage.Send"),
            },
        )

        @classmethod
        def get_authority(cls, tenant_id: str) -> str:
            """Where the people of the tenant ``tenant_id`` sign in. A Microsoft user ID
            means something only within its tenant."""
            return f"https://login.microsoftonline.com/{tenant_id}/v2.0"

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The user that Graph gives, keyed the way the bot finds the account of the
            person who writes to it in Teams."""
            user = await super().get_identity(access_token)
            card = await cls.service.get()
            return {
                **user,
                "authority": cls.get_authority(card.identity["tenant_id"]),
                "subject": user["id"],
            }

    @classmethod
    async def get_client(cls, connection) -> MicrosoftTeamsClient:
        """The channel calls of the sign-in ``connection``, with a token of the whole grant."""
        return MicrosoftTeamsClient(cls.host, await connection.get_access_token())

    @classmethod
    async def create_app_token(cls, scope: str) -> tuple[str, datetime]:
        """A token that Entra gives the app registration of the card for ``scope``, with no
        person, and when it ends."""
        card = await cls.get()
        response = await cls.request_app_token(
            tenant_id=card.identity["tenant_id"],
            client_id=card.identity["client_id"],
            client_secret=card.secrets["client_secret"],
            scope=scope,
        )
        # Entra refuses a wrong or expired secret with 400 or 401, as the card's check says.
        if response.status_code in (400, 401):
            raise MicrosoftError(
                f"Microsoft Entra gave the bot no token: {response.json()['error']}. Add a new "
                "client secret to the app registration, and paste it on the Microsoft Teams card."
            )
        if response.is_error:
            raise MicrosoftError(
                f"Microsoft Entra answered the token request with HTTP {response.status_code}"
            )
        tokens = response.json()
        return tokens["access_token"], Base.utc_now() + timedelta(seconds=tokens["expires_in"])

    @classmethod
    async def get_app_token(cls, resource: str) -> str:
        """The token of the app registration for ``resource``, ``bot`` or ``graph``, which
        the vault keeps until shortly before it ends. The Graph token reads the channels of
        each team whose owner gave the bot the read permission."""
        card = await cls.get()
        token, _ = await VaultSecret.get_or_mint_token(
            card.session,
            Audience.resource(cls.slug, resource, card.identity["client_id"]),
            on_miss=functools.partial(cls.create_app_token, APP_SCOPES[resource]),
        )
        return token

    @classmethod
    async def get_bot_client(cls) -> ApiClient:
        """Microsoft's client for the calls of the bot, at the address that Teams gave in
        its newest message."""
        kept_url = await get_client().get(SERVICE_URL_KEY)
        return ApiClient(
            kept_url.decode() if kept_url else SERVICE_URL,
            ClientOptions(token=await cls.get_app_token("bot")),
        )

    @classmethod
    async def download_file(cls, file: dict) -> bytes:
        """The bytes of ``file``, a file that a person attached to a message to the bot. The
        address of the file grants the download, so no error names it."""
        # Until 1 March 2027 the address holds a tempauth grant and takes no token. From that
        # day Microsoft takes only a token that a certificate made, and the card has none.
        try:
            async with httpx.AsyncClient(timeout=ServiceClient.timeout) as http:
                response = await http.get(file["content"]["downloadUrl"], follow_redirects=True)
        except httpx.HTTPError as error:
            raise MicrosoftError(
                f"Druks could not reach Teams to download {file['name']}: {type(error).__name__}"
            ) from error
        if not response.is_success:
            raise MicrosoftError(
                f"Teams answered the download of {file['name']} with HTTP {response.status_code}"
            )
        return response.content

    @classmethod
    async def read_package(cls, endpoint: str) -> bytes:
        """The Teams app package of the Druks bot, as a zip: its manifest and its two icons.
        The bot is the app registration of the card. ``endpoint``, the address of the
        dashboard, is the website that the manifest names."""
        client_id = (await cls.get()).identity["client_id"]
        manifest = {
            "manifestVersion": "1.30",
            "version": "1.0.0",
            "id": client_id,
            "developer": {
                "name": "Druks",
                "websiteUrl": endpoint,
                "privacyUrl": endpoint,
                "termsOfUseUrl": endpoint,
            },
            "name": {"short": "Druks"},
            "description": {
                "short": "Your Druks agent, in Microsoft Teams.",
                "full": "Talk to your Druks agent in a personal chat, and tag it in a channel.",
            },
            "icons": {"color": "color.png", "outline": "outline.png"},
            "accentColor": "#4DD4F4",
            # Without supportsFiles, Teams shows no way to attach a file in the personal chat.
            "bots": [{"botId": client_id, "scopes": ["personal", "team"], "supportsFiles": True}],
            "webApplicationInfo": {"id": client_id},
            # Teams asks a team owner for this permission when the owner adds the bot. It
            # lets the bot read the messages of the team's channels.
            "authorization": {
                "permissions": {
                    "resourceSpecific": [
                        {"name": "ChannelMessage.Read.Group", "type": "Application"}
                    ]
                }
            },
        }
        package = BytesIO()
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
            for icon in ("color.png", "outline.png"):
                archive.write(Path(__file__).with_name(icon), icon)
        return package.getvalue()
