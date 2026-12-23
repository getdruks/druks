from dataclasses import replace

from druks.services.google import GoogleOauth

from .client import GoogleAnalyticsClient

# Reads each Google Analytics property that the person can open. Druks offers no property
# selection, so each call names a property by its ID.
GOOGLE_ANALYTICS_READ_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"


class GoogleAnalytics(GoogleOauth):
    description = (
        "Reads reports from Google Analytics. Each person signs in to their own Google account."
    )
    docs = "https://docs.druks.ai/services/google#connect-a-google-cloud-oauth-client"
    host = "analyticsdata.googleapis.com"
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in, access={"read": (GOOGLE_ANALYTICS_READ_SCOPE,)}
        )

    @classmethod
    async def get_client(cls, connection) -> GoogleAnalyticsClient:
        """The Data API calls of the sign-in ``connection``, with a token of the whole grant."""
        return GoogleAnalyticsClient(cls.host, await connection.get_access_token())
