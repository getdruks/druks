from dataclasses import replace

from druks.services.google import GoogleOauth

# Makes and changes events on the calendars that the person owns. It reads no calendar
# of another person.
GOOGLE_CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"


class GoogleCalendar(GoogleOauth):
    description = (
        "A Google Cloud OAuth client that people sign in to their calendar through. In "
        "Google Cloud Console, enable the Google Calendar API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here."
    )
    host = "www.googleapis.com"
    reads_outside_content = True
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in, access={"events": (GOOGLE_CALENDAR_EVENTS_SCOPE,)}
        )
