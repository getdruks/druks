import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import Connection
from druks.services.microsoft import MicrosoftError

GRAPH = "https://graph.microsoft.com/v1.0"
CALENDAR = "AAMkAGI2TGuLAAA="
CALENDAR_URL = f"{GRAPH}/me/calendars/AAMkAGI2TGuLAAA%3D"
EVENT = "AAMkAGViNDU7zAAAAA7zAAAZb2ckAAA="
ANA = {"id": "object-ana", "email": "ana@contoso.example", "name": "Ana Lima"}
WATCHER = (
    Path(__file__).parents[1]
    / "druks/services/outlook_calendar/watchers/outlook-calendar-new-events.yaml"
)


@pytest.fixture
def outlook_calendar(declared_services):
    # No app of the suite uses Outlook Calendar, so only these tests declare it.
    service = import_module("druks.services.outlook_calendar").OutlookCalendar
    service_registry.register(service)
    return service


async def test_each_call_sends_graph_its_json_with_the_token_of_the_sign_in(
    outlook_calendar, microsoft, monkeypatch
):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    connection = Connection(outlook_calendar, SimpleNamespace(id="sign-in-1", identity=ANA))
    calendar = await outlook_calendar.get_client(connection)
    start, end = "2027-03-26T00:00:00+01:00", "2027-03-30T00:00:00+02:00"
    calendars = {"value": [{"id": CALENDAR, "name": "Calendar", "isDefaultCalendar": True}]}
    view = {"value": [{"id": EVENT, "subject": "Intro call"}]}
    schedule = {
        "schedules": ["bo@contoso.example"],
        "startTime": {"dateTime": "2027-03-29T09:00:00", "timeZone": "W. Europe Standard Time"},
        "endTime": {"dateTime": "2027-03-29T18:00:00", "timeZone": "W. Europe Standard Time"},
        "availabilityViewInterval": 60,
    }
    free_busy = {"value": [{"scheduleId": "bo@contoso.example", "availabilityView": "020000000"}]}
    event = {
        "subject": "Intro call",
        "start": {"dateTime": "2027-03-29T10:00:00", "timeZone": "W. Europe Standard Time"},
        "end": {"dateTime": "2027-03-29T10:30:00", "timeZone": "W. Europe Standard Time"},
        "attendees": [{"emailAddress": {"address": "bo@contoso.example"}, "type": "required"}],
        "isOnlineMeeting": True,
        "onlineMeetingProvider": "teamsForBusiness",
    }
    created = {"id": EVENT, **event, "transactionId": "lead-42-intro"}
    change = {"end": {"dateTime": "2027-03-29T11:00:00", "timeZone": "W. Europe Standard Time"}}
    updated = {"id": EVENT, **event, **change}
    microsoft.answers = [
        httpx.Response(200, json=calendars),
        httpx.Response(200, json=view),
        httpx.Response(200, json=free_busy),
        httpx.Response(201, json=created),
        httpx.Response(200, json=updated),
    ]

    assert await calendar.list_calendars() == calendars
    assert await calendar.list_events(CALENDAR, start, end, {"$top": 50}) == view
    assert await calendar.get_schedule(schedule) == free_busy
    assert await calendar.create_event(CALENDAR, event, transaction_id="lead-42-intro") == created
    assert await calendar.update_event(EVENT, change) == updated

    window = {"startDateTime": start, "endDateTime": end, "$top": 50}
    assert [(request.method, request.url) for request in microsoft.requests] == [
        ("GET", httpx.URL(f"{GRAPH}/me/calendars")),
        ("GET", httpx.URL(f"{CALENDAR_URL}/calendarView", params=window)),
        ("POST", httpx.URL(f"{GRAPH}/me/calendar/getSchedule")),
        ("POST", httpx.URL(f"{CALENDAR_URL}/events")),
        ("PATCH", httpx.URL(f"{GRAPH}/me/events/AAMkAGViNDU7zAAAAA7zAAAZb2ckAAA%3D")),
    ]
    assert {request.headers["Authorization"] for request in microsoft.requests} == {
        "Bearer at-graph"
    }
    assert json.loads(microsoft.requests[2].content) == schedule
    assert json.loads(microsoft.requests[3].content) == {**event, "transactionId": "lead-42-intro"}
    assert json.loads(microsoft.requests[4].content) == change


def test_the_packaged_watcher_names_a_call_of_the_client(outlook_calendar):
    assert WATCHER in check_manifests([])


def person(address: str) -> dict:
    """An organizer or an attendee of an event of Graph."""
    return {"emailAddress": {"name": address.partition("@")[0], "address": address}}


class Graph:
    """Microsoft Graph with the default calendar of Ana. A delta lists the item of each
    change, the newest first, so it lists an event that changed twice two times. Each
    request moves the clock of Graph on by ``seconds_per_request``, and the client reads
    that clock too."""

    def __init__(self) -> None:
        self.url = ""
        self.now = datetime(2027, 3, 29, 8, tzinfo=UTC)
        self.seconds_per_request = 0
        self.page_size = 10
        self.events = {}
        self.changes = []
        # The items of each sync and the number of changes when it started, by the number
        # that its $skiptoken gives.
        self.syncs = []
        # The next request to a path of refusals gets its refusal, once.
        self.refusals = {}
        self.pages = []
        self.reads = []

    def add(self, event_id: str, **properties) -> None:
        self.events[event_id] = {
            "id": event_id,
            "createdDateTime": f"{self.now:%Y-%m-%dT%H:%M:%S.%f}0Z",
            "type": "singleInstance",
            "isCancelled": False,
            "isAllDay": False,
            "subject": "Planning",
            "start": {"dateTime": "2027-04-01T09:00:00.0000000", "timeZone": "UTC"},
            "end": {"dateTime": "2027-04-01T09:30:00.0000000", "timeZone": "UTC"},
            "organizer": person("ana@contoso.example"),
            "attendees": [],
            **properties,
        }
        self.changes.append({"id": event_id})

    def edit(self, event_id: str, **properties) -> None:
        self.events[event_id].update(properties)
        self.changes.append({"id": event_id})

    def delete(self, event_id: str) -> None:
        del self.events[event_id]
        self.changes.append({"id": event_id, "@removed": {"reason": "deleted"}})

    def answer(self, path: str, query: dict) -> tuple[int, dict]:
        self.now += timedelta(seconds=self.seconds_per_request)
        if path in self.refusals:
            status, code = self.refusals.pop(path)
            return status, {"error": {"code": code, "message": "Graph refused the request."}}
        if path == "/beta/me/calendar/events/delta":
            self.pages.append(query)
            return 200, self.list_changes(query)
        event_id = unquote(path.removeprefix("/v1.0/me/events/"))
        self.reads.append(event_id)
        if event_id in self.events:
            return 200, self.events[event_id]
        return 404, {
            "error": {
                "code": "ErrorItemNotFound",
                "message": "The specified object was not found in the store.",
            }
        }

    def list_changes(self, query: dict) -> dict:
        """A page of a sync. The first sync lists each event of the calendar, and the sync
        of a deltaLink lists each change after that link."""
        if "$skiptoken" in query:
            sync, offset = (int(number) for number in query["$skiptoken"].split("."))
        else:
            sync, offset = len(self.syncs), 0
            if "$deltatoken" in query:
                items = self.changes[int(query["$deltatoken"]) :][::-1]
            else:
                items = [{"id": event_id} for event_id in self.events]
            self.syncs.append((items, len(self.changes)))
        items, end = self.syncs[sync]
        delta = f"{self.url}/beta/me/calendar/events/delta"
        page = {"value": items[offset : offset + self.page_size]}
        if offset + self.page_size < len(items):
            page["@odata.nextLink"] = f"{delta}?$skiptoken={sync}.{offset + self.page_size}"
        else:
            page["@odata.deltaLink"] = f"{delta}?$deltatoken={end}"
        return page


class GraphApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        status, answer = self.server.graph.answer(url.path, dict(parse_qsl(url.query)))
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def graph():
    graph = Graph()
    server = ThreadingHTTPServer(("127.0.0.1", 0), GraphApi)
    server.graph = graph
    graph.url = f"http://127.0.0.1:{server.server_port}"
    # shutdown() waits up to one poll interval.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield graph
    server.shutdown()
    server.server_close()


@pytest.fixture
async def calendar(outlook_calendar, graph, monkeypatch):
    """The calendar calls of the sign-in of Ana, at the fake Graph and on its clock."""
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    clock = Mock(wraps=datetime)
    clock.now.side_effect = lambda timezone: graph.now.astimezone(timezone)
    monkeypatch.setattr("druks.services.outlook_calendar.client.datetime", clock)
    monkeypatch.setattr(
        "druks.services.outlook_calendar.client.time",
        SimpleNamespace(monotonic=lambda: graph.now.timestamp()),
    )
    connection = Connection(outlook_calendar, SimpleNamespace(id="sign-in-1", identity=ANA))
    client = await outlook_calendar.get_client(connection)
    client.url = graph.url
    return client


async def test_the_first_sync_gives_no_old_event_and_goes_on_over_polls(graph, calendar):
    graph.page_size = 2
    for number in range(5):
        graph.add(f"old-{number}")
    graph.now += timedelta(days=1)
    # A request takes 20 seconds, so a poll reads two pages in its 40 seconds.
    graph.seconds_per_request = 20

    position, first = await calendar.list_new_events(None)
    position, second = await calendar.list_new_events(position)
    graph.add("new")
    position, third = await calendar.list_new_events(position)

    assert (first, second) == ([], [])
    assert [event["event_id"] for event in third] == ["new"]
    assert graph.pages == [{}, {"$skiptoken": "0.2"}, {"$skiptoken": "0.4"}, {"$deltatoken": "5"}]
    assert graph.reads == ["new"]
    assert "old" not in json.dumps(position)


async def test_a_round_gives_each_added_event_once_and_no_edit_or_deletion(graph, calendar):
    graph.add("weekly", type="seriesMaster")
    graph.add("review")
    graph.now += timedelta(days=1)
    position, _ = await calendar.list_new_events(None)
    graph.page_size = 2
    graph.add("n1")
    graph.add("n2")
    graph.delete("review")
    # Graph lists the series of a recurring meeting again when a day of it is cancelled.
    graph.edit("weekly", cancelledOccurrences=["OID.weekly.2027-04-05"])
    graph.edit("n2", subject="Moved")

    _, events = await calendar.list_new_events(position)

    assert [event["event_id"] for event in events] == ["n2", "n1"]
    # The pages are [n2, weekly], [review deleted, n2] and [n1].
    assert graph.reads == ["n2", "weekly", "n1"]


async def test_an_event_that_graph_lists_again_in_a_later_round_gives_nothing(graph, calendar):
    position, _ = await calendar.list_new_events(None)
    graph.add("n1")
    position, first = await calendar.list_new_events(position)
    graph.edit("n1", subject="Moved")
    position, second = await calendar.list_new_events(position)
    # A round that starts more than five minutes after n1 forgets n1.
    graph.now += timedelta(minutes=10)
    position, _ = await calendar.list_new_events(position)
    graph.edit("n1", subject="Moved again")
    position, third = await calendar.list_new_events(position)

    assert [event["event_id"] for event in first] == ["n1"]
    assert (second, third) == ([], [])
    assert "n1" not in json.dumps(position)


async def test_an_old_event_that_changes_right_after_the_first_sync_gives_nothing(graph, calendar):
    graph.add("old")
    graph.now += timedelta(minutes=1)
    position, _ = await calendar.list_new_events(None)
    # This round starts less than five minutes after the first sync.
    position, _ = await calendar.list_new_events(position)
    graph.edit("old", subject="Moved")

    _, events = await calendar.list_new_events(position)

    assert events == []


async def test_an_event_that_a_round_does_not_list_is_new_in_the_next_round(graph, calendar):
    position, _ = await calendar.list_new_events(None)
    graph.now += timedelta(hours=1)
    started = graph.now
    graph.add("n1")
    graph.add("n2")
    # A request takes 20 seconds, so the round stops after the page and n2.
    graph.seconds_per_request = 20
    position, _ = await calendar.list_new_events(position)
    graph.seconds_per_request = 0
    graph.add("during")
    # Graph made this event a minute before the round started, and lists it only now.
    graph.add("late", createdDateTime=f"{started - timedelta(minutes=1):%Y-%m-%dT%H:%M:%SZ}")
    graph.now += timedelta(minutes=10)
    position, _ = await calendar.list_new_events(position)
    _, events = await calendar.list_new_events(position)

    assert [event["event_id"] for event in events] == ["late", "during"]


async def test_a_cancelled_or_vanished_event_gives_nothing(graph, calendar):
    position, _ = await calendar.list_new_events(None)
    # The organizer cancels the lunch, and the calendar of Ana keeps it as cancelled.
    graph.add("lunch", organizer=person("bo@contoso.example"), isCancelled=True)
    # Graph lists brief for its addition too, and brief is gone when the call reads it.
    graph.add("brief")
    graph.delete("brief")

    _, events = await calendar.list_new_events(position)

    assert events == []


async def test_a_new_event_gives_plain_values(graph, calendar):
    position, _ = await calendar.list_new_events(None)
    graph.add(
        "intro",
        subject="Intro call",
        start={"dateTime": "2027-04-01T09:00:00.0000000", "timeZone": "UTC"},
        end={"dateTime": "2027-04-01T09:30:00.0000000", "timeZone": "UTC"},
        organizer=person("Ana@Contoso.example"),
        attendees=[person("BO@CONTOSO.EXAMPLE")],
    )
    graph.add(
        "offsite",
        subject="",
        isAllDay=True,
        start={"dateTime": "2027-04-01T00:00:00.0000000", "timeZone": "UTC"},
        end={"dateTime": "2027-04-03T00:00:00.0000000", "timeZone": "UTC"},
    )

    _, events = await calendar.list_new_events(position)

    assert events == [
        {
            "event_id": "offsite",
            "title": None,
            "starts_at": "2027-04-01",
            "ends_at": "2027-04-03",
            "organizer": "ana@contoso.example",
            "attendees": [],
            "has_outside_guests": False,
        },
        {
            "event_id": "intro",
            "title": "Intro call",
            "starts_at": "2027-04-01T09:00:00+00:00",
            "ends_at": "2027-04-01T09:30:00+00:00",
            "organizer": "ana@contoso.example",
            "attendees": ["bo@contoso.example"],
            "has_outside_guests": False,
        },
    ]


async def test_a_guest_with_another_domain_than_the_sign_in_is_from_outside(graph, calendar):
    position, _ = await calendar.list_new_events(None)
    graph.add("team", attendees=[person("bo@contoso.example")])
    graph.add("partner", attendees=[person("bo@contoso.example"), person("cy@fabrikam.example")])
    # The organizer alone is from outside.
    graph.add("invite", organizer=person("cy@fabrikam.example"))
    # Graph can give an address in the form of Exchange, which has no domain.
    graph.add("exchange", organizer=person("/o=ExchangeLabs/ou=Exchange/cn=Recipients/cn=bo"))

    _, events = await calendar.list_new_events(position)

    assert {event["event_id"]: event["has_outside_guests"] for event in events} == {
        "team": False,
        "partner": True,
        "invite": True,
        "exchange": False,
    }


@pytest.mark.parametrize(
    ("additions", "seconds_per_request", "first_poll"),
    [(7, 15, 2), (60, 0, 50)],
    ids=["40 seconds", "50 events"],
)
async def test_a_poll_stops_at_its_limit_and_the_next_polls_give_the_rest(
    graph, calendar, additions, seconds_per_request, first_poll
):
    position, _ = await calendar.list_new_events(None)
    graph.page_size = 3
    added = [f"new-{number}" for number in range(additions)]
    for event_id in added:
        graph.add(event_id)
    graph.seconds_per_request = seconds_per_request

    polls = []
    for _ in range(5):
        position, events = await calendar.list_new_events(position)
        polls.append([event["event_id"] for event in events])

    assert len(polls[0]) == first_poll
    assert sorted(event_id for poll in polls for event_id in poll) == sorted(added)


@pytest.mark.parametrize(
    ("status", "code"),
    [(410, "resyncRequired"), (400, "SyncStateNotFound")],
    ids=["reset", "expired"],
)
async def test_a_position_that_graph_dropped_syncs_again_and_gives_no_old_event(
    graph, calendar, status, code
):
    position, _ = await calendar.list_new_events(None)
    graph.add("seen")
    position, _ = await calendar.list_new_events(position)
    # The deltaLink of the position lists this event, and a new sync takes it as old.
    graph.add("unseen")
    graph.refusals["/beta/me/calendar/events/delta"] = (status, code)

    position, events = await calendar.list_new_events(position)
    graph.add("new")
    _, added = await calendar.list_new_events(position)

    assert events == []
    # The refused request of the deltaLink is not a page. A new sync has no token.
    assert graph.pages == [{}, {"$deltatoken": "0"}, {}, {"$deltatoken": "2"}]
    assert [event["event_id"] for event in added] == ["new"]


@pytest.mark.parametrize(
    ("status", "code"),
    [(503, "ServiceUnavailable"), (404, "MailboxNotEnabledForRESTAPI")],
    ids=["unavailable", "mailbox"],
)
async def test_another_refusal_raises_and_the_same_position_gives_the_events_again(
    graph, calendar, status, code
):
    position, _ = await calendar.list_new_events(None)
    for event_id in ("n1", "n2", "n3"):
        graph.add(event_id)
    # A request takes 20 seconds, so the poll stops after the page and n3.
    graph.seconds_per_request = 20
    position, first = await calendar.list_new_events(position)
    graph.seconds_per_request = 0
    graph.refusals["/v1.0/me/events/n1"] = (status, code)

    with pytest.raises(MicrosoftError) as refused:
        await calendar.list_new_events(position)
    _, events = await calendar.list_new_events(position)

    assert (refused.value.status_code, refused.value.code) == (status, code)
    assert [event["event_id"] for event in first + events] == ["n3", "n2", "n1"]
