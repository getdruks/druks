from urllib.parse import quote

from druks.services.microsoft import MicrosoftClient


class OutlookCalendarClient(MicrosoftClient):
    """The calendar calls of Microsoft Graph, on the calendars of the signed-in person. Each
    sends Graph's JSON as it is, and returns Graph's answer. The client sends no time zone
    preference, so Graph gives the times of a calendar view and of a schedule in UTC."""

    async def list_calendars(self) -> dict:
        return await self.request("GET", "/v1.0/me/calendars")

    async def list_events(
        self, calendar_id: str, start: str, end: str, params: dict | None = None
    ) -> dict:
        """One page of the calendar view of ``calendar_id``: each event from ``start`` to
        ``end``, and each occurrence of a recurring event as an event of its own. ``start``
        and ``end`` are ISO 8601 times, such as ``2026-03-29T09:00:00+02:00``. Graph reads a
        time with no offset as UTC. ``params`` are Graph's query parameters, such as
        ``{"$top": 100}``."""
        return await self.request(
            "GET",
            f"/v1.0/me/calendars/{quote(calendar_id, safe='')}/calendarView",
            params={"startDateTime": start, "endDateTime": end, **(params or {})},
        )

    async def get_schedule(self, body: dict) -> dict:
        """The free and busy times of the people, the distribution lists and the rooms that
        ``body`` names in ``schedules``."""
        return await self.request("POST", "/v1.0/me/calendar/getSchedule", json=body)

    async def create_event(self, calendar_id: str, body: dict, *, transaction_id: str) -> dict:
        """Make the event ``body`` in ``calendar_id``, and return it. Graph uses
        ``transaction_id`` to avoid a second event when the same create comes again, so a
        step gives the same one each time that it makes the same event."""
        return await self.request(
            "POST",
            f"/v1.0/me/calendars/{quote(calendar_id, safe='')}/events",
            json={**body, "transactionId": transaction_id},
        )

    async def update_event(self, event_id: str, body: dict) -> dict:
        return await self.request("PATCH", f"/v1.0/me/events/{quote(event_id, safe='')}", json=body)
