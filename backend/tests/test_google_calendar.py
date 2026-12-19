import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from druks.manifests.check import check_manifests
from druks.manifests.events import list_events
from druks.registry import service_registry
from druks.services import Connection
from druks.services.google import GoogleError

EVENTS = "/calendar/v3/calendars/primary/events"
START = datetime(2027, 3, 29, 8, tzinfo=UTC)
# The domain of a sign-in counts in any case.
ANA = {"sub": "1077", "email": "Ana@Contoso.example"}


@pytest.fixture
def google_calendar(declared_services):
    # No app of the suite uses Google Calendar, so only these tests declare it.
    service = import_module("druks.services.google_calendar").GoogleCalendar
    service_registry.register(service)
    return service


def test_the_editor_gives_the_inputs_of_a_list_a_yes_or_no_and_a_text_for_each_time(
    google_calendar,
):
    event = list_events(check_manifests([]))["google_calendar.event_created"]

    inputs = {entry.name: (entry.type, entry.many) for entry in event.inputs}
    # A text takes the date of an all-day event, and a time does not.
    assert inputs == {
        "event_id": ("markdown", False),
        "title": ("markdown", False),
        "starts_at": ("markdown", False),
        "ends_at": ("markdown", False),
        "organizer": ("markdown", False),
        "attendees": ("text", True),
        "has_outside_guests": ("boolean", False),
    }


def google_time(moment):
    """A time as Google writes the creation and the change of an event, to the millisecond."""
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def event_ids(events):
    return [event["event_id"] for event in events]


class Google:
    """Google Calendar with the primary calendar of Ana. Google keeps a log of the changes of
    the calendar, and a sync token is the number of changes that a sync saw. A sync with a
    token lists an event once for each of its changes after the token, as the event is now.
    Google promises no order of the changes, so the fake lists them by the ID of their event.
    A sync with no token lists each event that is not cancelled. Each change moves the clock
    of Google on by a second, and the client reads that clock too."""

    def __init__(self) -> None:
        self.url = ""
        self.clock = START
        self.page_size = 100
        self.events = {}
        self.log = []
        # The events and the end of each sync, by the number in its page token.
        self.syncs = []
        self.lost_before = 0
        # The next request gets the first refusal, once.
        self.refusals = []
        self.requests = []

    def add(self, event_id: str, **fields) -> None:
        self.clock += timedelta(seconds=1)
        self.events[event_id] = {
            "id": event_id,
            "status": "confirmed",
            "created": google_time(self.clock),
            "updated": google_time(self.clock),
            "start": {"dateTime": "2027-04-01T09:00:00+02:00", "timeZone": "Europe/Paris"},
            "end": {"dateTime": "2027-04-01T09:30:00+02:00", "timeZone": "Europe/Paris"},
            "organizer": {"email": "ana@contoso.example", "self": True},
            "eventType": "default",
            **fields,
        }
        self.log.append(event_id)

    def edit(self, event_id: str, **fields) -> None:
        self.clock += timedelta(seconds=1)
        self.events[event_id] |= {**fields, "updated": google_time(self.clock)}
        self.log.append(event_id)

    def cancel(self, event_id: str, **ids) -> None:
        """Delete an event, or cancel a day of a recurring event. Google then keeps only the
        IDs and the status of the event."""
        self.clock += timedelta(seconds=1)
        self.events[event_id] = {"id": event_id, "status": "cancelled", **ids}
        self.log.append(event_id)

    def lose_positions(self) -> None:
        self.lost_before = len(self.log)

    def answer(self, query: dict) -> tuple[int, dict]:
        if self.refusals:
            status = self.refusals.pop(0)
            return status, {"error": {"code": status, "message": "Google refused the request."}}
        if "pageToken" in query:
            sync, offset = (int(number) for number in query["pageToken"][0].split("."))
        else:
            sync, offset = len(self.syncs), 0
            if "syncToken" in query:
                start = int(query["syncToken"][0])
                if start < self.lost_before:
                    return 410, {
                        "error": {"code": 410, "message": "Sync token is no longer valid."}
                    }
                changed = self.log[start:]
            else:
                changed = [
                    event_id
                    for event_id, event in self.events.items()
                    if event["status"] != "cancelled"
                ]
            listed = sorted(
                event_id
                for event_id in changed
                if self.events[event_id].get("eventType", "default") in query["eventTypes"]
            )
            self.syncs.append((listed, len(self.log)))
        listed, end = self.syncs[sync]
        size = min(int(query["maxResults"][0]), self.page_size)
        page = {"kind": "calendar#events"}
        # An answer holds only the fields that the request names.
        if "items(" in query["fields"][0]:
            page["items"] = [self.events[event_id] for event_id in listed[offset : offset + size]]
        if offset + size < len(listed):
            page["nextPageToken"] = f"{sync}.{offset + size}"
        else:
            page["nextSyncToken"] = str(end)
        return 200, page


class GoogleApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        self.server.google.requests.append((self.headers["Authorization"], url.path, query))
        status, answer = self.server.google.answer(query)
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def google():
    google = Google()
    server = ThreadingHTTPServer(("127.0.0.1", 0), GoogleApi)
    server.google = google
    google.url = f"http://127.0.0.1:{server.server_port}"
    # shutdown() waits up to one poll interval.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield google
    server.shutdown()
    server.server_close()


@pytest.fixture
async def calendar(google_calendar, google, monkeypatch):
    """The calendar calls of the sign-in of Ana, at the fake Google and on its clock."""

    async def get_access_token(connection):
        return f"ya29.{connection.id}"

    monkeypatch.setattr(Connection, "get_access_token", get_access_token)
    clock = Mock(wraps=datetime)
    clock.now.side_effect = lambda timezone: google.clock.astimezone(timezone)
    monkeypatch.setattr("druks.services.google_calendar.client.datetime", clock)
    connection = Connection(google_calendar, SimpleNamespace(id="sign-in-1", identity=ANA))
    client = await google_calendar.get_client(connection)
    client.url = google.url
    return client


async def test_a_sync_reads_each_page_of_the_primary_calendar_with_the_token_of_the_sign_in(
    google, calendar
):
    google.page_size = 2
    for number in range(3):
        google.add(f"old-{number}")

    start, _ = await calendar.list_new_events(None)
    for number in range(3):
        google.add(f"new-{number}")
    position, events = await calendar.list_new_events(start)

    assert event_ids(events) == ["new-0", "new-1", "new-2"]
    assert start == {
        "sync_token": "3",
        "created_after": "2027-03-29T08:00:03+00:00",
        "delivered_events": {},
    }
    assert position["sync_token"] == "6"
    # The first sync asks for the tokens and for no event.
    first = {
        "eventTypes": ["default", "fromGmail"],
        "maxResults": ["2500"],
        "fields": ["nextPageToken,nextSyncToken"],
    }
    later = {
        **first,
        "fields": [
            "nextPageToken,nextSyncToken,items(id,status,created,updated,recurringEventId,"
            "summary,start,end,organizer(email),attendees(email,resource))"
        ],
        "syncToken": ["3"],
    }
    assert google.requests == [
        ("Bearer ya29.sign-in-1", EVENTS, first),
        ("Bearer ya29.sign-in-1", EVENTS, {**first, "pageToken": ["0.2"]}),
        ("Bearer ya29.sign-in-1", EVENTS, later),
        ("Bearer ya29.sign-in-1", EVENTS, {**later, "pageToken": ["1.2"]}),
    ]


async def test_an_edit_an_answer_a_deletion_and_a_changed_or_cancelled_day_give_no_event(
    google, calendar
):
    invited = {"email": "ana@contoso.example", "self": True, "responseStatus": "needsAction"}
    google.add("review", organizer={"email": "bo@contoso.example"}, attendees=[invited])
    google.add("lunch")
    google.add("standup")
    google.add("weekly", recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO"])
    position, _ = await calendar.list_new_events(None)
    # Ana accepts the review, renames the lunch, and deletes the standup.
    google.edit("review", attendees=[{**invited, "responseStatus": "accepted"}])
    google.edit("lunch", summary="Team lunch")
    google.cancel("standup")
    # Ana moves a day of the weekly meeting, and cancels another one.
    google.add(
        "weekly_20270412T070000Z",
        recurringEventId="weekly",
        originalStartTime={"dateTime": "2027-04-12T09:00:00+02:00"},
        start={"dateTime": "2027-04-12T11:00:00+02:00"},
        end={"dateTime": "2027-04-12T11:30:00+02:00"},
    )
    google.cancel(
        "weekly_20270419T070000Z",
        recurringEventId="weekly",
        originalStartTime={"dateTime": "2027-04-19T09:00:00+02:00"},
    )

    _, events = await calendar.list_new_events(position)

    assert events == []


async def test_a_new_event_gives_its_title_its_times_its_organizer_and_its_guests(google, calendar):
    position, _ = await calendar.list_new_events(None)
    google.add(
        "intro",
        summary="Intro call",
        organizer={"email": "Ana@Contoso.example", "self": True},
        attendees=[
            {"email": "Ana@Contoso.example", "organizer": True, "self": True},
            {"email": "BO@CONTOSO.EXAMPLE"},
            {"email": "c_1887@resource.calendar.google.com", "resource": True},
        ],
    )
    google.add("offsite", start={"date": "2027-04-01"}, end={"date": "2027-04-03"})
    google.add(
        "weekly",
        summary="Weekly sync",
        start={"dateTime": "2027-04-05T09:00:00+02:00", "timeZone": "Europe/Paris"},
        end={"dateTime": "2027-04-05T09:30:00+02:00", "timeZone": "Europe/Paris"},
        recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO"],
    )
    # Gmail makes the event of a flight from the mail of the booking.
    google.add(
        "flight",
        eventType="fromGmail",
        summary="Flight to Lisbon",
        start={"dateTime": "2027-04-02T07:15:00+02:00", "timeZone": "Europe/Paris"},
        end={"dateTime": "2027-04-02T08:50:00+01:00", "timeZone": "Europe/Lisbon"},
    )

    _, events = await calendar.list_new_events(position)

    ana = "ana@contoso.example"
    assert events == [
        {
            "event_id": "flight",
            "title": "Flight to Lisbon",
            "starts_at": "2027-04-02T07:15:00+02:00",
            "ends_at": "2027-04-02T08:50:00+01:00",
            "organizer": ana,
            "attendees": [],
            "has_outside_guests": False,
        },
        {
            "event_id": "intro",
            "title": "Intro call",
            "starts_at": "2027-04-01T09:00:00+02:00",
            "ends_at": "2027-04-01T09:30:00+02:00",
            "organizer": ana,
            "attendees": [ana, "bo@contoso.example"],
            "has_outside_guests": False,
        },
        {
            "event_id": "offsite",
            "title": None,
            "starts_at": "2027-04-01",
            "ends_at": "2027-04-03",
            "organizer": ana,
            "attendees": [],
            "has_outside_guests": False,
        },
        {
            "event_id": "weekly",
            "title": "Weekly sync",
            "starts_at": "2027-04-05T09:00:00+02:00",
            "ends_at": "2027-04-05T09:30:00+02:00",
            "organizer": ana,
            "attendees": [],
            "has_outside_guests": False,
        },
    ]


async def test_a_person_of_another_domain_is_an_outside_guest_and_a_room_or_a_calendar_is_not(
    google, calendar
):
    position, _ = await calendar.list_new_events(None)
    ana = {"email": "ana@contoso.example", "self": True}
    bo = {"email": "bo@contoso.example"}
    room = {"email": "c_1887@resource.calendar.google.com", "resource": True}
    google.add("colleagues", attendees=[ana, bo, room])
    google.add("customer", attendees=[ana, {"email": "Cy@Fabrikam.example"}])
    # The organizer alone is from outside.
    google.add("invitation", organizer={"email": "cy@fabrikam.example"}, attendees=[ana])
    # A shared calendar organizes the event, under an address of Google.
    google.add(
        "shared", organizer={"email": "c_8f2b@group.calendar.google.com"}, attendees=[ana, bo]
    )

    _, events = await calendar.list_new_events(position)

    assert {event["event_id"]: event["has_outside_guests"] for event in events} == {
        "colleagues": False,
        "customer": True,
        "invitation": True,
        "shared": False,
    }


async def test_an_import_of_120_events_comes_over_three_polls_with_each_event_once(
    google, calendar
):
    google.page_size = 40
    start, _ = await calendar.list_new_events(None)
    imported = [f"import-{number:03d}" for number in range(120)]
    for event_id in imported:
        google.add(event_id)
    # import-079 ends page 2 and starts page 3, and its edit is the newest change.
    google.edit("import-079", summary="Moved")

    first, events = await calendar.list_new_events(start)
    # The next poll reads the same changes again, so the position keeps the sync token.
    assert first == {
        **start,
        "delivered_events": {
            event_id: google.events[event_id]["created"] for event_id in imported[:50]
        },
    }
    second, more = await calendar.list_new_events(first)
    third, rest = await calendar.list_new_events(second)
    _, nothing = await calendar.list_new_events(third)

    assert event_ids(events + more + rest) == imported
    assert (len(events), len(more), len(rest), nothing) == (50, 50, 20, [])
    assert third == {
        "sync_token": "121",
        "created_after": google.clock.isoformat(),
        "delivered_events": {},
    }


async def test_the_start_goes_on_to_the_newest_change_and_a_poll_of_cancellations_keeps_it(
    google, calendar
):
    google.add("b-old")
    google.add("d-old")
    position, _ = await calendar.list_new_events(None)
    google.add("c-new")
    google.add("a-new")
    google.edit("b-old", summary="Moved")
    newest = google.clock
    google.cancel("d-old")

    # The sync lists a-new, b-old, c-new and d-old, and the change of b-old is the newest.
    position, events = await calendar.list_new_events(position)
    google.cancel("a-new")
    cancelled, nothing = await calendar.list_new_events(position)
    google.add("e-new")
    _, added = await calendar.list_new_events(cancelled)

    assert event_ids(events) == ["a-new", "c-new"]
    assert position == {
        "sync_token": "6",
        "created_after": newest.isoformat(),
        "delivered_events": {},
    }
    assert nothing == []
    assert cancelled == {**position, "sync_token": "7"}
    assert event_ids(added) == ["e-new"]


async def test_a_sync_token_that_google_lost_goes_on_from_now(google, calendar):
    start, _ = await calendar.list_new_events(None)
    google.add("lost")
    google.lose_positions()

    position, events = await calendar.list_new_events(start)
    # The event is older than the new start, so an edit of it gives nothing.
    google.edit("lost", summary="Moved")
    google.add("next")
    _, added = await calendar.list_new_events(position)

    assert events == []
    assert position == {
        "sync_token": "1",
        "created_after": "2027-03-29T08:00:01+00:00",
        "delivered_events": {},
    }
    assert event_ids(added) == ["next"]


async def test_another_refusal_of_google_raises_google_error(google, calendar):
    start, _ = await calendar.list_new_events(None)
    google.refusals = [403]

    with pytest.raises(GoogleError) as raised:
        await calendar.list_new_events(start)

    assert raised.value.status_code == 403
