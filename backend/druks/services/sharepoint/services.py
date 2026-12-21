from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import SharepointClient


class Sharepoint(MicrosoftOauth):
    title = "SharePoint"
    description = (
        "A Microsoft Entra app registration that people sign in to their SharePoint sites "
        "through. In the Microsoft Entra admin center, register an app for the accounts in "
        "this organizational directory only. Add the platform Web with the redirect URI: the "
        "address of this dashboard, then /api/oauth/callback. Under API permissions, add the "
        "delegated Microsoft Graph permissions User.Read, offline_access and Sites.Read.All. "
        "Add Sites.ReadWrite.All only when an app makes or changes list items. Neither needs "
        "admin consent, unless your tenant does not let people consent to apps. Add a client "
        "secret. Paste the Directory (tenant) ID, the Application (client) ID and the secret "
        "here. A token reaches each site that the person can open, not only the site that an "
        "app names. Each token of a sign-in holds each Sites permission that the person "
        "consented to, so use this app registration for this card only."
    )
    host = "graph.microsoft.com"
    reads_outside_content = True
    required = False

    class Authentication(MicrosoftOauth.Authentication):
        sign_in = replace(
            MicrosoftOauth.Authentication.sign_in,
            access={"read": ("Sites.Read.All",), "write": ("Sites.ReadWrite.All",)},
        )

    @classmethod
    async def get_client(cls, connection) -> SharepointClient:
        """The list calls of the sign-in ``connection``, with a token of the whole grant."""
        return SharepointClient(cls.host, await connection.get_access_token())
