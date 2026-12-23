from dataclasses import replace

from druks.services.google import GoogleOauth

from .client import GoogleDocsClient

# Each reaches every document that the person can open. Druks offers no file selection,
# so a step works on a document by an ID that it already has. Write also asks for drive,
# as other Google Docs integrations do: copying, finding, and sharing a document go
# through the Drive API.
GOOGLE_DOCS_READ_SCOPE = "https://www.googleapis.com/auth/documents.readonly"
GOOGLE_DOCS_WRITE_SCOPE = "https://www.googleapis.com/auth/documents"


class GoogleDocs(GoogleOauth):
    description = (
        "Reads and writes documents in Google Docs. Each person signs in to their own Google "
        "account."
    )
    docs = "https://docs.druks.ai/services/google#connect-a-google-cloud-oauth-client"
    host = "docs.googleapis.com"
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            access={
                "read": (GOOGLE_DOCS_READ_SCOPE,),
                "write": (GOOGLE_DOCS_WRITE_SCOPE, "https://www.googleapis.com/auth/drive"),
            },
        )

    @classmethod
    async def get_client(cls, connection) -> GoogleDocsClient:
        return GoogleDocsClient(cls.host, await connection.get_access_token())
