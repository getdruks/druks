from dataclasses import replace

from druks.services.google import GoogleOauth

from .client import GoogleSlidesClient

# Each reaches every presentation that the person can open. Druks offers no file selection,
# so a step works on a presentation by an ID that it already has. Neither asks for drive:
# finding and exporting a presentation go through the Google Drive service.
GOOGLE_SLIDES_READ_SCOPE = "https://www.googleapis.com/auth/presentations.readonly"
GOOGLE_SLIDES_WRITE_SCOPE = "https://www.googleapis.com/auth/presentations"


class GoogleSlides(GoogleOauth):
    description = (
        "Reads and writes presentations in Google Slides. Each person signs in to their own "
        "Google account."
    )
    docs = "https://docs.druks.ai/services/google#connect-a-google-cloud-oauth-client"
    host = "slides.googleapis.com"
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            access={
                "read": (GOOGLE_SLIDES_READ_SCOPE,),
                "write": (GOOGLE_SLIDES_WRITE_SCOPE,),
            },
        )

    @classmethod
    async def get_client(cls, connection) -> GoogleSlidesClient:
        """The Slides calls of the sign-in ``connection``, with a token of the whole grant."""
        return GoogleSlidesClient(cls.host, await connection.get_access_token())
