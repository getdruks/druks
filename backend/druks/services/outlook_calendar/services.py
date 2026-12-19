from dataclasses import replace

from druks.services.microsoft import MicrosoftOauth

from .client import OutlookCalendarClient


class OutlookCalendar(MicrosoftOauth):
    description = (
        "A Microsoft Entra app registration that people sign in to their Outlook calendar "
        "through. In the Microsoft Entra admin center, register an app for the accounts "
        "in this organizational directory only. Add the platform Web with the redirect "
        "URI: the address of this dashboard, then /api/oauth/callback. Under API "
        "permissions, add the delegated Microsoft Graph permissions User.Read, "
        "offline_access and Calendars.Read. Add Calendars.ReadWrite only when an app makes "
        "or changes events. Add a client secret. Paste the Directory (tenant) ID, the "
        "Application (client) ID and the secret here. Each token of a sign-in holds each "
        "Calendars permission that the person consented to, so use this app registration "
        "for this card only."
    )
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
