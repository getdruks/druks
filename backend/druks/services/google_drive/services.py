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
        "Reads and uploads files in Google Drive. Each person signs in to their own Google account."
    )
    docs = "https://docs.druks.ai/services/google#connect-a-google-cloud-oauth-client"
    host = "www.googleapis.com"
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
