import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import set_endpoint
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.calendly.com"
TOKEN = "secret-calendly-token"
SECRET = "webhook-signing-key"
USER = f"{API}/users/AAAAAAAAAAAAAAAA"
ORGANIZATION = f"{API}/organizations/BBBBBBBBBBBBBBBB"
INTRO = f"{API}/event_types/CCCCCCCCCCCCCCCC"
EVENT = f"{API}/scheduled_events/DDDDDDDDDDDDDDDD"
WEBHOOK = f"{API}/webhook_subscriptions/EEEEEEEEEEEEEEEE"
MISSING_SCOPES = "This operation requires the scopes listed in the 'required_scopes' array."
# Calendly's answer to a member who lists the events of the whole organization.
DENIED = "You do not have permission to access this resource."


def listed(*items, next_page_token=None, next_page=None) -> httpx.Response:
    """One page of a list of Calendly."""
    pagination = {
        "count": len(items),
        "next_page": next_page,
        "previous_page": None,
        "next_page_token": next_page_token,
        "previous_page_token": None,
    }
    return httpx.Response(200, json={"collection": list(items), "pagination": pagination})


def refused(status: int, title: str, message: str, **fields) -> httpx.Response:
    """Calendly's error JSON."""
    return httpx.Response(status, json={"title": title, "message": message, **fields})


@pytest.fixture
def calendly(declared_services):
    # No app of the suite uses Calendly, so only the tests that need it declare it.
    module = import_module("druks.services.calendly")
    service_registry.register(module.Calendly)
    return module


@pytest.fixture
def calendly_api(monkeypatch):
    """Calendly: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(calendly, monkeypatch):
    card = SimpleNamespace(
        identity={"email": "bo@example.com"},
        secrets={"api_key": TOKEN, "webhook_secret": SECRET},
    )
    monkeypatch.setattr(calendly.Calendly, "get", AsyncMock(return_value=card))
    return await calendly.Calendly.get_client()


async def test_the_card_names_the_calendly_user_of_the_token(calendly, calendly_api):
    user = {
        "uri": USER,
        "name": "Bo Silva",
        "slug": "bo-silva",
        "email": "bo@example.com",
        "scheduling_url": "https://calendly.com/bo-silva",
        "timezone": "Europe/Lisbon",
        "current_organization": ORGANIZATION,
        "resource_type": "User",
    }
    calendly_api.answers = [httpx.Response(200, json={"resource": user})]
    settings = calendly.Calendly.settings_model(api_key=TOKEN, webhook_secret=SECRET)

    assert await calendly.Calendly.verify(settings) == {"email": "bo@example.com"}

    [request] = calendly_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/users/me")
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(401, "Unauthenticated", "The access token was revoked"),
            "HTTP 401: Unauthenticated: The access token was revoked",
        ),
        (
            refused(403, "Insufficient scope", MISSING_SCOPES, required_scopes=["users:read"]),
            f"HTTP 403: Insufficient scope: {MISSING_SCOPES} Required scopes: users:read.",
        ),
    ],
    ids=["revoked token", "token without users:read"],
)
async def test_the_card_refuses_a_token_that_calendly_does_not_accept(
    calendly, calendly_api, answer, reason
):
    calendly_api.answers = [answer]
    settings = calendly.Calendly.settings_model(api_key=TOKEN, webhook_secret=SECRET)

    with pytest.raises(ServiceConnectError) as raised:
        await calendly.Calendly.verify(settings)

    assert str(raised.value) == f"Calendly answered GET {API}/users/me with {reason}"


async def test_the_card_refuses_a_token_when_calendly_gives_no_answer(
    calendly, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    settings = calendly.Calendly.settings_model(api_key=TOKEN, webhook_secret=SECRET)

    with pytest.raises(ServiceConnectError) as raised:
        await calendly.Calendly.verify(settings)

    assert str(raised.value) == "Druks could not reach Calendly. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_calendly_its_json_with_the_token(client, calendly_api):
    set_endpoint("https://druks.example")
    intro = {"uri": INTRO, "name": "Intro call", "slug": "intro", "active": True}
    event = {
        "uri": EVENT,
        "name": "Intro call",
        "status": "active",
        "start_time": "2027-03-29T08:00:00.000000Z",
        "end_time": "2027-03-29T08:30:00.000000Z",
        "event_type": INTRO,
    }
    invitee = {
        "uri": f"{EVENT}/invitees/FFFFFFFFFFFFFFFF",
        "email": "ana@example.com",
        "name": "Ana Lima",
        "status": "active",
        "event": EVENT,
    }
    link = {
        "booking_url": "https://calendly.com/d/abcd-brv8/intro-call",
        "owner": INTRO,
        "owner_type": "EventType",
    }
    scope = {"scope": "user", "organization": ORGANIZATION, "user": USER}
    events = ["invitee.created", "invitee.canceled"]
    subscription = {
        **scope,
        "uri": WEBHOOK,
        "callback_url": "https://druks.example/_external/calendly/events/",
        "state": "active",
        "events": events,
        "group": None,
        "creator": USER,
    }
    calendly_api.answers = [
        listed(intro),
        listed(event),
        listed(invitee),
        httpx.Response(201, json={"resource": link}),
        httpx.Response(201, json={"resource": subscription}),
        httpx.Response(204),
    ]
    active_types = {"user": USER, "active": True}
    active_events = {"user": USER, "status": "active"}

    assert await client.list_event_types(active_types) == [intro]
    assert await client.list_scheduled_events(active_events) == [event]
    assert await client.list_invitees(EVENT) == [invitee]
    assert await client.create_scheduling_link(INTRO) == link
    assert await client.create_webhook_subscription(scope) == subscription
    await client.delete_webhook_subscription(WEBHOOK)

    page = {"count": 100}
    assert [(request.method, request.url) for request in calendly_api.requests] == [
        ("GET", httpx.URL(f"{API}/event_types", params={**active_types, **page})),
        ("GET", httpx.URL(f"{API}/scheduled_events", params={**active_events, **page})),
        ("GET", httpx.URL(f"{EVENT}/invitees", params=page)),
        ("POST", httpx.URL(f"{API}/scheduling_links")),
        ("POST", httpx.URL(f"{API}/webhook_subscriptions")),
        ("DELETE", httpx.URL(WEBHOOK)),
    ]
    assert {request.headers["Authorization"] for request in calendly_api.requests} == {
        f"Bearer {TOKEN}"
    }
    *_, linked, subscribed, _deleted = calendly_api.requests
    assert [json.loads(request.content) for request in (linked, subscribed)] == [
        {"max_event_count": 1, "owner": INTRO, "owner_type": "EventType"},
        {
            **scope,
            "url": "https://druks.example/_external/calendly/events/",
            "events": events,
            "signing_key": SECRET,
        },
    ]


async def test_a_list_reads_the_next_page_by_its_token_from_the_host_of_calendly(
    client, calendly_api
):
    first = {"uri": INTRO}
    last = {"uri": f"{API}/event_types/GGGGGGGGGGGGGGGG"}
    # The client reads the token of the next page, and never the URL beside it.
    elsewhere = "https://elsewhere.example/event_types?page_token=page-2"
    calendly_api.answers = [
        listed(first, next_page_token="page-2", next_page=elsewhere),
        listed(last),
    ]

    assert await client.list_event_types({"organization": ORGANIZATION}) == [first, last]

    page = {"organization": ORGANIZATION, "count": 100}
    assert [request.url for request in calendly_api.requests] == [
        httpx.URL(f"{API}/event_types", params=page),
        httpx.URL(f"{API}/event_types", params={**page, "page_token": "page-2"}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (refused(403, "Permission Denied", DENIED), f"HTTP 403: Permission Denied: {DENIED}"),
        (
            refused(
                400,
                "Invalid Argument",
                "The supplied parameters are invalid.",
                details=[
                    {"parameter": "min_start_time", "message": "is not a valid time"},
                    {"message": "min_start_time must be before max_start_time"},
                ],
            ),
            "HTTP 400: Invalid Argument: The supplied parameters are invalid. min_start_time: "
            "is not a valid time min_start_time must be before max_start_time",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["events of the organization to a member", "invalid parameters", "page with no json"],
)
async def test_a_refused_call_raises_the_message_of_calendly(
    calendly, client, calendly_api, answer, reason
):
    calendly_api.answers = [answer]

    with pytest.raises(calendly.CalendlyError) as raised:
        await client.list_scheduled_events({"organization": ORGANIZATION})

    assert str(raised.value) == f"Calendly answered GET {API}/scheduled_events with {reason}"
