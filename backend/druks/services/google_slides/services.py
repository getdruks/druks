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
        "A Google Cloud OAuth client that people sign in to their presentations through. In "
        "Google Cloud Console, enable the Google Slides API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here."
    )
    host = "slides.googleapis.com"
    reads_outside_content = True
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
