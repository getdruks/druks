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
        "Reads and writes spreadsheets in Google Sheets. Each person signs in to their own "
        "Google account."
    )
    docs = "https://docs.druks.ai/services/google#connect-a-google-cloud-oauth-client"
    host = "sheets.googleapis.com"
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            access={
                "read": (GOOGLE_SHEETS_READ_SCOPE,),
                "write": (GOOGLE_SHEETS_WRITE_SCOPE, "https://www.googleapis.com/auth/drive"),
            },
        )
