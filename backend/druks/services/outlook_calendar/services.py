from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import OutlookCalendarClient


class OutlookCalendar(MicrosoftOauth):
    description = (
        "Reads and writes events in Outlook Calendar. Each person signs in to their own "
        "Microsoft account."
    )
    docs = "https://docs.druks.ai/services/microsoft#connect-a-microsoft-entra-app-registration"
    host = "graph.microsoft.com"
    required = False

    class Authentication(MicrosoftOauth.Authentication):
        sign_in = replace(
            MicrosoftOauth.Authentication.sign_in,
            access={"read": ("Calendars.Read",), "write": ("Calendars.ReadWrite",)},
        )

    @classmethod
    async def get_client(cls, connection) -> OutlookCalendarClient:
        """The calendar calls of the sign-in ``connection``, with a token of the whole grant
        and the address of the person who signed in."""
        return OutlookCalendarClient(
            cls.host, await connection.get_access_token(), connection.row.identity["email"]
        )
