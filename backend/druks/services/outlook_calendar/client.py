import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx

from druks.services.microsoft import MicrosoftClient, MicrosoftError

# A watcher stops its call after 60 seconds, and the run keeps the old position. A poll asks
# for no page and no event after 40 seconds, so the request under way has 20 seconds to end.
POLL_SECONDS = 40
# How many new events one poll gives. The next poll gives the rest.
POLL_EVENTS = 50
# Graph can list a change some time after it happens, and its clock can differ from the
# clock of Druks. So an event that Graph made shortly before a round of changes started can
# come in the next round, and it is still new there.
OVERLAP = timedelta(minutes=5)
# What a poll reads of a changed event.
EVENT_PROPERTIES = "createdDateTime,isCancelled,isAllDay,subject,start,end,organizer,attendees"


def read_address(person: dict) -> str | None:
    """The mail address of ``person``, an organizer or an attendee of Graph, in lowercase.
    None when the address has no domain: Graph can give an address in the form of Exchange,
    such as ``/o=ExchangeLabs/ou=Exchange Administrative Group/cn=Recipients/cn=ana``."""
    address = (person["emailAddress"].get("address") or "").lower()
    if "@" in address:
        return address


def read_time(value: dict, is_all_day: bool) -> str:
    """A start or an end of Graph, which is in UTC, as ISO 8601 text. An all-day event goes
    from midnight to midnight, so each of its times is a date."""
    moment = datetime.fromisoformat(value["dateTime"]).replace(tzinfo=UTC)
    if is_all_day:
        return moment.date().isoformat()
    return moment.isoformat()


def read_event(event: dict, domain: str) -> dict:
    """The fields of ``outlook_calendar.event_created`` for ``event`` of Graph. A guest is from
    outside when the domain of their address is not ``domain``, the domain of the person."""
    organizer = read_address(event["organizer"])
    attendees = [address for attendee in event["attendees"] if (address := read_address(attendee))]
    return {
        "event_id": event["id"],
        "title": event["subject"] or None,
        "starts_at": read_time(event["start"], event["isAllDay"]),
        "ends_at": read_time(event["end"], event["isAllDay"]),
        "organizer": organizer,
        "attendees": attendees,
        "has_outside_guests": any(
            address and address.rpartition("@")[2] != domain for address in [organizer, *attendees]
        ),
    }


class OutlookCalendarClient(MicrosoftClient):
    """The calendar calls of Microsoft Graph, on the calendars of the signed-in person, whose
    address is ``email``. Each call but ``list_new_events`` sends Graph's JSON as it is, and
    returns Graph's answer. The client sends no time zone preference, so Graph gives the times
    of a calendar view, of a schedule and of an event in UTC."""

    calls = ("list_new_events",)

    def __init__(self, host: str, auth: httpx.Auth, email: str) -> None:
        super().__init__(host, auth)
        self.email = email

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

    async def get_event(self, event_id: str, params: dict | None = None) -> dict:
        """The event ``event_id``. ``params`` are Graph's query parameters, such as
        ``{"$select": "subject,start,end"}``."""
        return await self.request(
            "GET", f"/v1.0/me/events/{quote(event_id, safe='')}", params=params
        )

    async def list_event_changes(self) -> dict:
        """The first page of a sync of the events of the default calendar, through the event
        delta of Graph's beta, a preview. The sync lists each event that the calendar has,
        and a recurring event once, as its series master. An event of a page holds only its
        ``id``, ``type``, ``start`` and ``end``. ``get_next_page`` reads the
        ``@odata.nextLink`` of a page. The last page has an ``@odata.deltaLink`` in its
        place, which lists each event that changed after the sync, and a deleted event with
        ``@removed``."""
        return await self.request("GET", "/beta/me/calendar/events/delta")

    async def list_new_events(self, position: dict | None) -> tuple[dict, list[dict]]:
        """The events that were added to the default calendar after ``position``, and the
        position after them. An edit, a deletion and a cancelled event give nothing. Without a
        position, the call syncs the calendar as it is now and gives no event. A poll gives
        at most ``POLL_EVENTS`` events and reads for ``POLL_SECONDS``. The next poll goes on
        from its position.

        Graph says which events changed, and not which are new. So the call reads each
        changed event, and an event that Graph made at or after ``created_since`` is new. A
        round of changes reads Graph's pages from one deltaLink to the next. When a round
        ends, ``created_since`` moves to the time when the round started, less ``OVERLAP``.
        ``emitted`` holds each event that the call gave and that Graph made at or after
        ``created_since``, so an event that Graph lists again gives nothing. ``pending``
        holds the changed events of the last page that the call did not read yet. When Graph
        no longer has the position, it answers 410 or ``syncStateNotFound``, and the call
        syncs the calendar again."""
        stop_at = time.monotonic() + POLL_SECONDS
        if not position:
            position = await self._start_sync()
        elif not position["round_started_at"]:
            # The deltaLink of the round that ended starts the next round.
            position = {
                **position,
                "round_started_at": datetime.now(UTC).isoformat(),
                "next_link": position["delta_link"],
            }
        # A step of an app that fails runs again with the same position, so the call changes
        # copies.
        position = {
            **position,
            "pending": [*position["pending"]],
            "emitted": {**position["emitted"]},
        }
        domain = self.email.rpartition("@")[2].lower()
        events = []
        while position["pending"] or position["next_link"]:
            if len(events) >= POLL_EVENTS or time.monotonic() >= stop_at:
                return position, events
            if position["pending"]:
                event_id = position["pending"].pop(0)
                if event_id in position["emitted"]:
                    continue
                try:
                    event = await self.get_event(event_id, {"$select": EVENT_PROPERTIES})
                except MicrosoftError as error:
                    # A person can delete an event before the call reads it. Graph also answers
                    # 404 for a mailbox that it cannot read, and the event is then still there.
                    if error.status_code != 404 or error.code.lower() != "erroritemnotfound":
                        raise
                    continue
                created_since = datetime.fromisoformat(position["created_since"])
                created = event["createdDateTime"]
                if not event["isCancelled"] and datetime.fromisoformat(created) >= created_since:
                    position["emitted"][event_id] = created
                    events.append(read_event(event, domain))
            else:
                try:
                    page = await self.get_next_page(position["next_link"])
                except MicrosoftError as error:
                    # Graph resets a sync with 410. For a position that it no longer keeps, it
                    # answers syncStateNotFound, which Exchange spells SyncStateNotFound.
                    if error.status_code != 410 and error.code.lower() != "syncstatenotfound":
                        raise
                    position = await self._start_sync()
                    continue
                position["next_link"] = page.get("@odata.nextLink")
                position["delta_link"] = page.get("@odata.deltaLink")
                # Each event of the first sync is one that the calendar already had.
                if position["created_since"]:
                    position["pending"] = [
                        change["id"] for change in page["value"] if "@removed" not in change
                    ]
        # The round read each of its pages and each changed event of them.
        round_started_at = datetime.fromisoformat(position["round_started_at"])
        # The first sync reads no event, so an event that Graph made before the first sync
        # started is old, also when a later round starts less than OVERLAP after it.
        created_since = round_started_at
        if position["created_since"]:
            created_since = max(
                datetime.fromisoformat(position["created_since"]), round_started_at - OVERLAP
            )
        emitted = {
            event_id: created
            for event_id, created in position["emitted"].items()
            if datetime.fromisoformat(created) >= created_since
        }
        return {
            **position,
            "created_since": created_since.isoformat(),
            "emitted": emitted,
            "round_started_at": None,
        }, events

    async def _start_sync(self) -> dict:
        """The position of a new sync of the default calendar, after its first page."""
        round_started_at = datetime.now(UTC).isoformat()
        page = await self.list_event_changes()
        return {
            "created_since": None,
            "emitted": {},
            "round_started_at": round_started_at,
            "pending": [],
            "next_link": page.get("@odata.nextLink"),
            "delta_link": page.get("@odata.deltaLink"),
        }
