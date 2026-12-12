from dataclasses import replace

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
        "app registration for this card only."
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
