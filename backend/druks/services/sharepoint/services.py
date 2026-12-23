from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import SharepointClient


class Sharepoint(MicrosoftOauth):
    title = "SharePoint"
    description = (
        "Reads and writes list items in SharePoint. Each person signs in to their own Microsoft "
        "account."
    )
    docs = "https://docs.druks.ai/services/microsoft#connect-a-microsoft-entra-app-registration"
    host = "graph.microsoft.com"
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
