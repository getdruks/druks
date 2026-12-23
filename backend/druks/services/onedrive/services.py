from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import OnedriveClient


class Onedrive(MicrosoftOauth):
    title = "OneDrive"
    description = (
        "Reads and uploads files in OneDrive. Each person signs in to their own Microsoft account."
    )
    docs = "https://docs.druks.ai/services/microsoft#connect-a-microsoft-entra-app-registration"
    host = "graph.microsoft.com"
    required = False

    class Authentication(MicrosoftOauth.Authentication):
        # Each call stays in the OneDrive of the person, so no name asks for Files.Read.All
        # or Files.ReadWrite.All, which also reach the files of other people and of sites.
        sign_in = replace(
            MicrosoftOauth.Authentication.sign_in,
            access={"read": ("Files.Read",), "write": ("Files.ReadWrite",)},
        )

    @classmethod
    async def get_client(cls, connection) -> OnedriveClient:
        """The file calls of the sign-in ``connection``, with a token of the whole grant."""
        return OnedriveClient(cls.host, await connection.get_access_token())
