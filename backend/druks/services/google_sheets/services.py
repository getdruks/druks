from dataclasses import replace

from druks.services.google import GoogleOauth

# Each reaches every spreadsheet that the person can open. Druks offers no file selection,
# so a step works on a spreadsheet by an ID that it already has. Write also asks for drive,
# as other Google Sheets integrations do: copying, finding, and sharing a spreadsheet go
# through the Drive API.
GOOGLE_SHEETS_READ_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
GOOGLE_SHEETS_WRITE_SCOPE = "https://www.googleapis.com/auth/spreadsheets"


class GoogleSheets(GoogleOauth):
    description = (
        "A Google Cloud OAuth client that people sign in to their spreadsheets through. In "
        "Google Cloud Console, enable the Google Sheets API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here. "
        "Google restricts the drive scope of google_sheets.write: on the OAuth consent "
        "screen, leave Publishing status as Testing, and add each person who signs in "
        "as a Test user."
    )
    host = "sheets.googleapis.com"
    reads_outside_content = True
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            access={
                "read": (GOOGLE_SHEETS_READ_SCOPE,),
                "write": (GOOGLE_SHEETS_WRITE_SCOPE, "https://www.googleapis.com/auth/drive"),
            },
        )
