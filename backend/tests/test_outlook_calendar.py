import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

GRAPH = "https://graph.microsoft.com/v1.0"
CALENDAR = "AAMkAGI2TGuLAAA="
CALENDAR_URL = f"{GRAPH}/me/calendars/AAMkAGI2TGuLAAA%3D"
EVENT = "AAMkAGViNDU7zAAAAA7zAAAZb2ckAAA="


@pytest.fixture
def outlook_calendar(declared_services):
    # No app of the suite uses Outlook Calendar, so only these tests declare it.
    return import_module("druks.services.outlook_calendar").OutlookCalendar


async def test_each_call_sends_graph_its_json_with_the_token_of_the_sign_in(
    outlook_calendar, microsoft, monkeypatch
):
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-graph"))
    connection = Connection(outlook_calendar, SimpleNamespace(id="sign-in-1"))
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
