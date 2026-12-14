from dataclasses import replace

from druks.services.google import GoogleOauth

from .client import GoogleSearchConsoleClient

# Reads the data of each Search Console property that the person can open, and changes none.
GOOGLE_SEARCH_CONSOLE_READ_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"


class GoogleSearchConsole(GoogleOauth):
    description = (
        "A Google Cloud OAuth client that people sign in to Google Search Console through. In "
        "Google Cloud Console, enable the Google Search Console API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here."
    )
    # Google's discovery document names this host for each call of the API. Its reference
    # pages name www.googleapis.com/webmasters/v3.
    host = "searchconsole.googleapis.com"
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            access={"read": (GOOGLE_SEARCH_CONSOLE_READ_SCOPE,)},
        )

    @classmethod
    async def get_client(cls, connection) -> GoogleSearchConsoleClient:
        """The Search Console calls of the sign-in ``connection``, with a token of the whole
        grant."""
        return GoogleSearchConsoleClient(cls.host, await connection.get_access_token())
