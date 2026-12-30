from datetime import UTC, datetime

import httpx

from druks.services.google import GoogleClient, GoogleError

EVENTS = "/calendar/v3/calendars/primary/events"
EVENT_TYPES = ["default", "fromGmail"]
# The largest page of Google, so that a sync of a large calendar takes few requests.
EVENTS_A_PAGE = 2500
PAGE_FIELDS = "nextPageToken,nextSyncToken"
# What a call reads of each event of the calendar, to know the event later.
EVENT_FIELDS = "items(id,status,recurrence,recurringEventId,end(date,dateTime))"
# What a call reads of a change.
CHANGE_FIELDS = (
    "items(id,status,recurrence,recurringEventId,summary,start,end,organizer(email),"
    "attendees(email,resource))"
)
NEW_EVENTS_A_CALL = 50
CALENDAR_DOMAIN = "calendar.google.com"


def read_address(person: dict) -> str | None:
    """The address of ``person``, an organizer or an attendee of Google, in lowercase. None
    when Google gives no address."""
    if person.get("email"):
        return person["email"].lower()


def read_end(event: dict) -> str:
    """The end of ``event`` as Google gives it: a time, or for an all-day event the date of
    the day after its last day."""
    return event["end"].get("dateTime") or event["end"]["date"]


def read_event(event: dict, domain: str) -> dict:
    """The fields of ``google_calendar.event_created`` for ``event`` of Google. A room is no
    guest. A guest is from outside when the domain of their address is not ``domain``, the
    domain of the person, and is not the domain of a calendar."""
    organizer = read_address(event.get("organizer", {}))
    attendees = [
        address
        for attendee in event.get("attendees", [])
        if not attendee.get("resource") and (address := read_address(attendee))
    ]
    domains = {address.rpartition("@")[2] for address in [organizer, *attendees] if address}
    return {
        "event_id": event["id"],
        "title": event.get("summary") or None,
        # An all-day event has a date and no time.
        "starts_at": event["start"].get("dateTime") or event["start"]["date"],
        "ends_at": read_end(event),
        "organizer": organizer,
        "attendees": attendees,
        "has_outside_guests": any(
            each != domain and not each.endswith(CALENDAR_DOMAIN) for each in domains
        ),
    }


class GoogleCalendarClient(GoogleClient):
    """The calls that follow the events of the primary calendar of the signed-in person, whose
    address is ``email``."""

    calls = ("list_changes", "list_new_events")

    def __init__(self, host: str, auth: httpx.Auth, email: str) -> None:
        super().__init__(host, auth)
        self.email = email

    async def list_changes(self, position: str | None) -> tuple[str, list[dict]]:
        """The position to go on from, and the changes of the events of the primary calendar
        after ``position``, in no order. A position is a sync token of Google. A change holds
        the fields of ``CHANGE_FIELDS``. Google lists the ordinary events and the events from
        Gmail, and a recurring event as its series and its changed days. Without a position,
        the call returns each event of the calendar, with the fields of ``EVENT_FIELDS``."""
        params = {
            "eventTypes": EVENT_TYPES,
            "maxResults": EVENTS_A_PAGE,
            "fields": f"{PAGE_FIELDS},{EVENT_FIELDS}",
        }
        if position:
            params |= {"syncToken": position, "fields": f"{PAGE_FIELDS},{CHANGE_FIELDS}"}
        page = await self.request("GET", EVENTS, params=params)
        # A page with no change holds no items.
        changes = page.get("items", [])
        while "nextPageToken" in page:
            params = {**params, "pageToken": page["nextPageToken"]}
            page = await self.request("GET", EVENTS, params=params)
            changes += page.get("items", [])
        return page["nextSyncToken"], changes

    async def list_new_events(self, position: dict | None) -> tuple[dict, list[dict]]:
        """The position to go on from, and the events that came to the primary calendar after
        the position, with the fields of ``google_calendar.event_created``. An event is new
        when the calendar did not hold it before: an event that the person makes, and an
        invitation, also to an event that somebody made long before. An edit, an answer to an
        invitation, a deletion and a changed or cancelled day of a series of the calendar are
        not new. Neither is an event that ended before today. A call gives each event once,
        and at most 50 events. The next call gives the rest. Without a position, or when
        Google refuses the sync token with HTTP 410, the call reads the calendar as it is
        now, and returns the position of now and no event.

        The position holds Google's sync token and ``known_events``: each series of the
        calendar, and each other event with the day that it ends, until that day is over.
        So the position stays as small as the calendar of the days to come."""
        try:
            sync_token, changes = await self.list_changes(position and position["sync_token"])
        except GoogleError as error:
            # Google no longer has the sync token.
            if position and error.status_code == 410:
                return await self.list_new_events(None)
            raise
        today = datetime.now(UTC).date().isoformat()
        # A failed poll runs again with the same position, so the call leaves it as it is.
        known_events = dict(position["known_events"]) if position else {}
        # Google lists a series and its changed days in no order.
        series = known_events.keys() | {
            change["id"] for change in changes if "recurrence" in change
        }
        domain = self.email.rpartition("@")[2].lower()
        events = []
        for change in changes:
            event_id = change["id"]
            # A cancelled change can hold only its IDs and its status.
            if change["status"] == "cancelled":
                known_events.pop(event_id, None)
            # A changed day of a series of the calendar is no event of its own.
            elif change.get("recurringEventId") not in series:
                # A series has no last day here: its end is the end of its first day.
                last_day = None if "recurrence" in change else read_end(change)[:10]
                if position and event_id not in known_events and (last_day or today) >= today:
                    if len(events) == NEW_EVENTS_A_CALL:
                        # The next call reads the same changes again, and gives the rest.
                        return {**position, "known_events": known_events}, events
                    events.append(read_event(change, domain))
                known_events[event_id] = last_day
        return {
            "sync_token": sync_token,
            "known_events": {
                event_id: last_day
                for event_id, last_day in known_events.items()
                if (last_day or today) >= today
            },
        }, events
