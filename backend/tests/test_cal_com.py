import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.cal.com/v2"
KEY = "cal_live_secret-key"
BOOKING = "bFJeNb2uX8ANpT3JL5EfXw"
MOVED = "kT7Ln4qR2sV9wX1yZ3aB5c"
ATTENDEE = {"name": "Ana Lima", "email": "ana@example.com", "timeZone": "America/Sao_Paulo"}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: intro_calls
workflows:
  - name: list_event_types
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s https://api.cal.com/v2/event-types \\
            -H "Authorization: Bearer $CAL_COM_API_KEY" \\
            -H "cal-api-version: 2026-06-12"
        secrets: [cal_com.api_key]
"""


def answered(data) -> httpx.Response:
    """Cal.com's answer to a request that it accepts."""
    return httpx.Response(200, json={"status": "success", "data": data})


def refused(status: int, code: str, message: str, path: str) -> httpx.Response:
    """Cal.com's error JSON."""
    body = {
        "status": "error",
        "timestamp": "2027-03-26T10:00:00.000Z",
        "path": path,
        "error": {
            "code": code,
            "message": message,
            "details": {"statusCode": status, "message": message},
        },
    }
    return httpx.Response(status, json=body)


@pytest.fixture
def cal_com(declared_services):
    # No app of the suite uses Cal.com, so only the tests that need it declare it.
    module = import_module("druks.services.cal_com")
    service_registry.register(module.CalCom)
    return module


@pytest.fixture
def cal_com_api(monkeypatch):
    """Cal.com: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(cal_com, monkeypatch):
    card = SimpleNamespace(identity={"username": "bo"}, secrets={"api_key": KEY})
    monkeypatch.setattr(cal_com.CalCom, "get", AsyncMock(return_value=card))
    return await cal_com.CalCom.get_client()


async def test_the_card_names_the_account_of_the_api_key(cal_com, cal_com_api):
    account = {"id": 7, "username": "bo", "email": "bo@example.com", "timeZone": "Europe/Lisbon"}
    cal_com_api.answers = [answered(account)]

    assert await cal_com.CalCom.verify(cal_com.CalCom.settings_model(api_key=KEY)) == {
        "username": "bo",
        "email": "bo@example.com",
    }

    [request] = cal_com_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/me")
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert "cal-api-version" not in request.headers


async def test_the_card_refuses_an_expired_api_key(cal_com, cal_com_api):
    message = "ApiAuthStrategy - api key - Your api key is expired"
    cal_com_api.answers = [refused(401, "UnauthorizedException", message, "/v2/me")]

    with pytest.raises(ServiceConnectError) as raised:
        await cal_com.CalCom.verify(cal_com.CalCom.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Cal.com answered GET {API}/me with HTTP 401: UnauthorizedException: ApiAuthStrategy "
        "- api key - Your api key is expired Paste a current API key on the Cal.com card."
    )


async def test_the_card_refuses_a_key_when_cal_com_gives_no_answer(cal_com, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await cal_com.CalCom.verify(cal_com.CalCom.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Cal.com. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_cal_com_its_json_with_the_version_of_its_endpoint(
    client, cal_com_api
):
    event_type = {"id": 42, "slug": "intro", "title": "Intro call", "lengthInMinutes": 30}
    # Lisbon is on summer time, UTC+1, from 28 March 2027.
    slots = {
        "2027-03-29": [
            {"start": "2027-03-29T09:00:00.000+01:00"},
            {"start": "2027-03-29T09:30:00.000+01:00"},
        ],
    }
    create = {"eventTypeId": 42, "start": "2027-03-29T08:00:00Z", "attendee": ATTENDEE}
    booking = {
        "id": 91,
        "uid": BOOKING,
        "status": "accepted",
        "start": "2027-03-29T08:00:00.000Z",
        "end": "2027-03-29T08:30:00.000Z",
        "eventTypeId": 42,
    }
    reschedule = {"start": "2027-03-29T08:30:00Z", "reschedulingReason": "Ana asked for later."}
    moved = {
        **booking,
        "id": 92,
        "uid": MOVED,
        "start": "2027-03-29T08:30:00.000Z",
        "end": "2027-03-29T09:00:00.000Z",
    }
    cancelled = {**moved, "status": "cancelled"}
    lisbon = {"timeZone": "Europe/Lisbon"}
    cal_com_api.answers = [
        answered([event_type]),
        answered(slots),
        answered(booking),
        answered(moved),
        answered(cancelled),
    ]

    assert await client.list_event_types() == [event_type]
    assert await client.list_slots(42, "2027-03-29", "2027-03-30", lisbon) == slots
    assert await client.create_booking(create) == booking
    assert await client.reschedule_booking(BOOKING, reschedule) == moved
    assert await client.cancel_booking(MOVED) == cancelled

    window = {"eventTypeId": 42, "start": "2027-03-29", "end": "2027-03-30"}
    assert [(request.method, request.url) for request in cal_com_api.requests] == [
        ("GET", httpx.URL(f"{API}/event-types")),
        ("GET", httpx.URL(f"{API}/slots", params={**window, **lisbon})),
        ("POST", httpx.URL(f"{API}/bookings")),
        ("POST", httpx.URL(f"{API}/bookings/{BOOKING}/reschedule")),
        ("POST", httpx.URL(f"{API}/bookings/{MOVED}/cancel")),
    ]
    assert [request.headers["cal-api-version"] for request in cal_com_api.requests] == [
        "2026-06-12",
        "2024-09-04",
        "2026-02-25",
        "2026-02-25",
        "2026-02-25",
    ]
    assert {request.headers["Authorization"] for request in cal_com_api.requests} == {
        f"Bearer {KEY}"
    }
    listed, found, *written = cal_com_api.requests
    assert not listed.content and not found.content
    assert [json.loads(request.content) for request in written] == [create, reschedule, {}]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(
                400,
                "BadRequestException",
                "attendee property is wrong, email property is wrong,email must be an email",
                "/v2/bookings",
            ),
            "HTTP 400: BadRequestException: attendee property is wrong, email property is "
            "wrong,email must be an email",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["invalid attendee", "page with no json"],
)
async def test_a_refused_call_raises_the_message_of_cal_com(
    cal_com, client, cal_com_api, answer, reason
):
    cal_com_api.answers = [answer]
    attendee = {**ATTENDEE, "email": "ana"}
    body = {"eventTypeId": 42, "start": "2027-03-29T08:00:00Z", "attendee": attendee}

    with pytest.raises(cal_com.CalComError) as raised:
        await client.create_booking(body)

    assert str(raised.value) == f"Cal.com answered POST {API}/bookings with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_cal_com(cal_com, tmp_path):
    app_file = tmp_path / "intro_calls.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
