from dataclasses import replace

from druks.services.google import GoogleOauth

from .client import GoogleSearchConsoleClient

# Reads the data of each Search Console property that the person can open, and changes none.
GOOGLE_SEARCH_CONSOLE_READ_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"


class GoogleSearchConsole(GoogleOauth):
    description = (
        "Reads search traffic from Google Search Console. Each person signs in to their own "
        "Google account."
    )
    docs = "https://docs.druks.ai/services/google#connect-a-google-cloud-oauth-client"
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
