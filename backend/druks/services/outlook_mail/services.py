from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import OutlookMailClient


class OutlookMail(MicrosoftOauth):
    description = (
        "Reads and sends mail in Outlook. Each person signs in to their own Microsoft account."
    )
    docs = "https://docs.druks.ai/services/microsoft#connect-a-microsoft-entra-app-registration"
    host = "graph.microsoft.com"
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
