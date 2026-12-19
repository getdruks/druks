from dataclasses import replace

from druks.services.google import GoogleOauth

from .client import GoogleCalendarClient

# Makes and changes events on the calendars that the person owns. It reads no calendar
# of another person.
GOOGLE_CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"
# Reads the events on the calendars that the person owns, and changes nothing.
GOOGLE_CALENDAR_READ_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned.readonly"


class GoogleCalendar(GoogleOauth):
    description = (
        "A Google Cloud OAuth client that people sign in to their calendar through. In "
        "Google Cloud Console, enable the Google Calendar API, and create an OAuth 2.0 "
        "Client ID of type Web application. Add the authorized redirect URI: the address "
        "of this dashboard, then /api/oauth/callback. Paste the ID and the secret here."
    )
    host = "www.googleapis.com"
    required = False

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            access={
                "events": (GOOGLE_CALENDAR_EVENTS_SCOPE,),
                "read": (GOOGLE_CALENDAR_READ_SCOPE,),
            },
        )

    @classmethod
    async def get_client(cls, connection) -> GoogleCalendarClient:
        """The calendar calls of the sign-in ``connection``, with a token of the whole grant
        and the address of the person who signed in."""
        return GoogleCalendarClient(
            cls.host, await connection.get_access_token(), connection.row.identity["email"]
        )
