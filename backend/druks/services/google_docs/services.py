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
        "A Google Cloud OAuth client that people sign in to their documents through. In "
        "Google Cloud Console, enable the Google Docs API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here. "
        "Google restricts the drive scope of google_docs.write: on the OAuth consent "
        "screen, leave Publishing status as Testing, and add each person who signs in "
        "as a Test user."
    )
    host = "docs.googleapis.com"
    reads_outside_content = True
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
