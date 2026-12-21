from dataclasses import replace

from druks.services.google import GoogleOauth

from .client import GoogleDriveClient

# Read reaches each file that the person can open. Files reaches only the files that this
# client made or that the person opened with it. Druks offers no file picker, so these are
# the files that an app uploaded.
GOOGLE_DRIVE_READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
GOOGLE_DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"


class GoogleDrive(GoogleOauth):
    description = (
        "A Google Cloud OAuth client that people sign in to their Google Drive through. In "
        "Google Cloud Console, enable the Google Drive API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here. "
        "Google restricts the drive.readonly scope of google_drive.read: on the OAuth "
        "consent screen, leave Publishing status as Testing, and add each person who signs "
        "in as a Test user. Google does not restrict the drive.file scope of "
        "google_drive.files."
    )
    host = "www.googleapis.com"
    reads_outside_content = True
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            access={
                "read": (GOOGLE_DRIVE_READ_SCOPE,),
                "files": (GOOGLE_DRIVE_FILE_SCOPE,),
            },
        )

    @classmethod
    async def get_client(cls, connection) -> GoogleDriveClient:
        """The Drive calls of the sign-in ``connection``, with a token of the whole grant."""
        return GoogleDriveClient(cls.host, await connection.get_access_token())
