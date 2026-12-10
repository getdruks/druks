from dataclasses import replace

from druks.services.google import GoogleOauth

# Reaches only the spreadsheets that this client made. It reads no other file of the
# person.
GOOGLE_SHEETS_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"


class GoogleSheets(GoogleOauth):
    description = (
        "A Google Cloud OAuth client that people sign in to their spreadsheets through. In "
        "Google Cloud Console, enable the Google Sheets API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here."
    )
    host = "sheets.googleapis.com"
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in, access={"files": (GOOGLE_SHEETS_FILE_SCOPE,)}
        )
