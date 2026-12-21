from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import OnedriveClient


class Onedrive(MicrosoftOauth):
    title = "OneDrive"
    description = (
        "A Microsoft Entra app registration that people sign in to their OneDrive through. "
        "In the Microsoft Entra admin center, register an app for the accounts in this "
        "organizational directory only. Add the platform Web with the redirect URI: the "
        "address of this dashboard, then /api/oauth/callback. Under API permissions, add "
        "the delegated Microsoft Graph permissions User.Read, offline_access and Files.Read. "
        "Add Files.ReadWrite only when an app uploads files. Neither needs admin consent. "
        "Add a client secret. Paste the Directory (tenant) ID, the Application (client) ID "
        "and the secret here. Each token of a sign-in holds each Files permission that the "
        "person consented to, so use this app registration for this card only."
    )
    host = "graph.microsoft.com"
    reads_outside_content = True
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
