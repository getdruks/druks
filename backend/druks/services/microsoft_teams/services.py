import json
import zipfile
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from druks.services.microsoft import MicrosoftOauth

from .client import MicrosoftTeamsClient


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
    async def get_client(cls, connection) -> MicrosoftTeamsClient:
        """The channel calls of the sign-in ``connection``, with a token of the whole grant."""
        return MicrosoftTeamsClient(cls.host, await connection.get_access_token())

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
            "bots": [{"botId": client_id, "scopes": ["personal", "team"]}],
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
