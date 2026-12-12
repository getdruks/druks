from urllib.parse import quote

import httpx

from .exceptions import CalComError

# Cal.com versions each endpoint on its own. Without its version, an endpoint answers as an
# older version of itself.
EVENT_TYPES_VERSION = "2026-06-12"
SLOTS_VERSION = "2024-09-04"
BOOKINGS_VERSION = "2026-02-25"


class CalComClient:
    """Cal.com's API v2, as the account of one API key. Each call sends Cal.com's JSON as it
    is, with the ``cal-api-version`` of its endpoint, and returns the ``data`` of Cal.com's
    answer."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, *, version: str = "", **values) -> dict | list:
        headers = {**self.headers, "cal-api-version": version} if version else self.headers
        async with httpx.AsyncClient(
            headers=headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()["data"]
        try:
            error = response.json()["error"]
            message = f"{error['code']}: {error['message']}"
        except (ValueError, KeyError):
            # A proxy in front of Cal.com answers some failures with no JSON.
            message = response.reason_phrase
        if response.status_code == 401:
            # Cal.com refuses an expired API key as it refuses a wrong one.
            message += " Paste a current API key on the Cal.com card."
        raise CalComError(
            f"Cal.com answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}"
        )

    async def list_event_types(self, params: dict | None = None) -> list[dict]:
        """The event types that ``params`` finds, Cal.com's query parameters such as
        ``{"username": "ana"}``. With no ``params``, the event types of the account of the API
        key, the hidden ones included."""
        return await self.request(
            "GET", "/v2/event-types", version=EVENT_TYPES_VERSION, params=params
        )

    async def list_slots(
        self, event_type_id: int, start: str, end: str, params: dict | None = None
    ) -> dict:
        """The free slots of the event type ``event_type_id`` from ``start`` to ``end``, by
        day, such as ``{"2027-03-29": [{"start": "2027-03-29T08:00:00.000Z"}]}``. ``start``
        and ``end`` are a day, such as ``2027-03-29``, or a time in UTC. ``params`` are
        Cal.com's other query parameters, such as ``{"timeZone": "Europe/Lisbon"}``. With no
        ``timeZone``, each slot is in UTC."""
        return await self.request(
            "GET",
            "/v2/slots",
            version=SLOTS_VERSION,
            params={"eventTypeId": event_type_id, "start": start, "end": end, **(params or {})},
        )

    async def create_booking(self, body: dict) -> dict | list[dict]:
        """Book the slot that ``body`` names, and return the booking. Cal.com takes the
        ``start`` of ``body`` in UTC. A recurring event type gives a list: one booking for
        each occurrence. A create that runs again can make a second booking."""
        return await self.request("POST", "/v2/bookings", version=BOOKINGS_VERSION, json=body)

    async def reschedule_booking(self, booking_uid: str, body: dict) -> dict:
        """Move the booking ``booking_uid`` to the ``start`` of ``body``, and return the new
        booking. The new booking has a uid of its own, and Cal.com cancels the old one."""
        return await self.request(
            "POST",
            f"/v2/bookings/{quote(booking_uid, safe='')}/reschedule",
            version=BOOKINGS_VERSION,
            json=body,
        )

    async def cancel_booking(self, booking_uid: str, body: dict | None = None) -> dict | list[dict]:
        """Cancel the booking ``booking_uid``, and return it. ``body`` is Cal.com's, such as
        ``{"cancellationReason": "The lead withdrew."}``. The uid of a recurring booking
        cancels each of its occurrences, and gives a list."""
        return await self.request(
            "POST",
            f"/v2/bookings/{quote(booking_uid, safe='')}/cancel",
            version=BOOKINGS_VERSION,
            json=body or {},
        )
