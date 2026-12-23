from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import MicrosoftExcelClient


class MicrosoftExcel(MicrosoftOauth):
    description = (
        "Reads and writes Excel workbooks. Each person signs in to their own Microsoft account."
    )
    docs = "https://docs.druks.ai/services/microsoft#connect-a-microsoft-entra-app-registration"
    host = "graph.microsoft.com"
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
