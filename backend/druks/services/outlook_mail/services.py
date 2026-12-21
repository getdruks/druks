from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import OutlookMailClient


class OutlookMail(MicrosoftOauth):
    description = (
        "A Microsoft Entra app registration that people sign in to their Outlook mailbox "
        "through. In the Microsoft Entra admin center, register an app for the accounts "
        "in this organizational directory only. Add the platform Web with the redirect "
        "URI: the address of this dashboard, then /api/oauth/callback. Under API "
        "permissions, add the delegated Microsoft Graph permissions User.Read, "
        "offline_access, Mail.Read, Mail.ReadWrite and Mail.Send. Add a client secret. "
        "Paste the Directory (tenant) ID, the Application (client) ID and the secret "
        "here. Each token of a sign-in holds each Mail permission that the person "
        "consented to, so use this app registration for this card only."
    )
    host = "graph.microsoft.com"
    reads_outside_content = True
    required = False

    class Authentication(MicrosoftOauth.Authentication):
        # Mail.ReadWrite makes and changes drafts, and does not send. Only Mail.Send sends.
        sign_in = replace(
            MicrosoftOauth.Authentication.sign_in,
            access={"read": ("Mail.Read",), "write": ("Mail.ReadWrite",), "send": ("Mail.Send",)},
        )

    @classmethod
    async def get_client(cls, connection) -> OutlookMailClient:
        """The mail calls of the sign-in ``connection``, with a token of the whole grant."""
        return OutlookMailClient(cls.host, await connection.get_access_token())
