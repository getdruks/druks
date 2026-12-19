from datetime import UTC, datetime

from druks.services.google import GoogleClient, GoogleError

EVENTS = "/calendar/v3/calendars/primary/events"
EVENT_TYPES = ["default", "fromGmail"]
# The largest page of Google, so that a sync of a large calendar takes few requests.
EVENTS_A_PAGE = 2500
PAGE_FIELDS = "nextPageToken,nextSyncToken"
# What a call reads of a change.
CHANGE_FIELDS = (
    "items(id,status,created,updated,recurringEventId,summary,start,end,organizer(email),"
    "attendees(email,resource))"
)
NEW_EVENTS_A_CALL = 50
CALENDAR_DOMAIN = "calendar.google.com"


def read_address(person: dict) -> str | None:
    """The address of ``person``, an organizer or an attendee of Google, in lowercase. None
    when Google gives no address."""
    if person.get("email"):
        return person["email"].lower()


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
        "ends_at": event["end"].get("dateTime") or event["end"]["date"],
        "organizer": organizer,
        "attendees": attendees,
        "has_outside_guests": any(
            each != domain and not each.endswith(CALENDAR_DOMAIN) for each in domains
        ),
    }


class GoogleCalendarClient(GoogleClient):
    """The calls that follow the events of the primary calendar of the signed-in person, whose
    address is ``email``."""

    def __init__(self, host: str, access_token: str, email: str) -> None:
        super().__init__(host, access_token)
        self.email = email

    async def list_changes(self, position: str | None) -> tuple[str, list[dict]]:
        """The position to go on from, and the changes of the events of the primary calendar
        after ``position``, in no order. A position is a sync token of Google. A change holds
        the fields of ``CHANGE_FIELDS``. Google lists the ordinary events and the events from
        Gmail, and a recurring event as its series and its changed days. Without a position,
        the call reads each page of the calendar for the position of now, and returns no
        change."""
        params = {"eventTypes": EVENT_TYPES, "maxResults": EVENTS_A_PAGE, "fields": PAGE_FIELDS}
        if position:
            params |= {"syncToken": position, "fields": f"{PAGE_FIELDS},{CHANGE_FIELDS}"}
        page = await self.request("GET", EVENTS, params=params)
        # A page with no change, and each page of a sync with no position, hold no items.
        changes = page.get("items", [])
        while "nextPageToken" in page:
            params = {**params, "pageToken": page["nextPageToken"]}
            page = await self.request("GET", EVENTS, params=params)
            changes += page.get("items", [])
        return page["nextSyncToken"], changes

    async def list_new_events(self, position: dict | None) -> tuple[dict, list[dict]]:
        """The position to go on from, and the events that Google created in the primary
        calendar after the position, with the fields of ``google_calendar.event_created``. An
        edit, an answer to an invitation, a deletion and a changed or cancelled day of a
        recurring event are not new. A call gives each event once, and at most 50 events. The
        next call gives the rest. Without a position, or when Google refuses the sync token
        with HTTP 410, the call reads the calendar as it is now, and returns the position of
        now and no event.

        The position holds Google's sync token, ``created_after``, and the events that the
        call gave since that time. An event is new when Google created it after
        ``created_after``. When a call gives each new event of its changes, ``created_after``
        goes on to the newest ``updated`` of the changes that are not cancelled. Google lists
        the changes in no order, so the newest change, not the last one, is the time up to
        which the call saw each event that Google created. A cancelled change can hold no
        time, so a call with only cancelled changes keeps ``created_after``."""
        if not position:
            created_after = datetime.now(UTC)
            sync_token, _ = await self.list_changes(None)
            return {
                "sync_token": sync_token,
                "created_after": created_after.isoformat(),
                "delivered_events": {},
            }, []
        try:
            sync_token, changes = await self.list_changes(position["sync_token"])
        except GoogleError as error:
            # Google no longer has the sync token.
            if error.status_code == 410:
                return await self.list_new_events(None)
            raise
        created_after = datetime.fromisoformat(position["created_after"])
        # A failed poll runs again with the same position, so the call leaves it as it is.
        delivered_events = dict(position["delivered_events"])
        domain = self.email.rpartition("@")[2].lower()
        events = []
        for change in changes:
            # A cancelled change can hold only its IDs and its status.
            if (
                change["status"] != "cancelled"
                # A changed day of a recurring event names its series.
                and "recurringEventId" not in change
                and datetime.fromisoformat(change["created"]) > created_after
                and change["id"] not in delivered_events
            ):
                if len(events) == NEW_EVENTS_A_CALL:
                    return {**position, "delivered_events": delivered_events}, events
                delivered_events[change["id"]] = change["created"]
                events.append(read_event(change, domain))
        change_times = [
            datetime.fromisoformat(change["updated"])
            for change in changes
            if change["status"] != "cancelled"
        ]
        created_after = max([created_after, *change_times])
        return {
            "sync_token": sync_token,
            "created_after": created_after.isoformat(),
            "delivered_events": {
                event_id: created
                for event_id, created in delivered_events.items()
                if datetime.fromisoformat(created) > created_after
            },
        }, events
