from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import MicrosoftExcelClient


class MicrosoftExcel(MicrosoftOauth):
    description = (
        "A Microsoft Entra app registration that people sign in to their Excel workbooks "
        "through. In the Microsoft Entra admin center, register an app for the accounts "
        "in this organizational directory only. Add the platform Web with the redirect "
        "URI: the address of this dashboard, then /api/oauth/callback. Under API "
        "permissions, add the delegated Microsoft Graph permissions User.Read, "
        "offline_access and Files.ReadWrite. Add Files.ReadWrite.All only when an app "
        "opens workbooks in SharePoint or workbooks that other people share. Add a client "
        "secret. Paste the Directory (tenant) ID, the Application (client) ID and the "
        "secret here. Each token of a sign-in holds each Files permission that the person "
        "consented to, so use this app registration for this card only."
    )
    host = "graph.microsoft.com"
    reads_outside_content = True
    required = False

    class Authentication(MicrosoftOauth.Authentication):
        # Each workbook call needs Files.ReadWrite, also a read, so no name is read-only.
        sign_in = replace(
            MicrosoftOauth.Authentication.sign_in,
            access={"write": ("Files.ReadWrite",), "write_all": ("Files.ReadWrite.All",)},
        )

    @classmethod
    async def get_client(cls, connection) -> MicrosoftExcelClient:
        """The workbook calls of the sign-in ``connection``, with a token of the whole grant."""
        return MicrosoftExcelClient(cls.host, await connection.get_access_token())
