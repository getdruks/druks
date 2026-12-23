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
        "Reads and writes events in Google Calendar. Each person signs in to their own Google "
        "account."
    )
    docs = "https://docs.druks.ai/services/google#connect-a-google-cloud-oauth-client"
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
