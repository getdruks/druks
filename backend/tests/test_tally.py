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

API = "https://api.tally.so"
KEY = "tly-secret-key"
SECRET = "webhook-signing-secret"
LEADS = {"id": "VwbNEw", "name": "Leads", "workspaceId": "kwob3J", "status": "PUBLISHED"}
CONTACT = {"id": "qnGe3Z", "name": "Contact us", "workspaceId": "kwob3J", "status": "DRAFT"}


def listed(form, *, page, has_more) -> httpx.Response:
    """One page of the forms of Tally, of one form each."""
    return httpx.Response(
        200, json={"items": [form], "page": page, "limit": 500, "total": 2, "hasMore": has_more}
    )


@pytest.fixture
def tally(declared_services):
    # No app of the suite uses Tally, so only the tests that need it declare it.
    module = import_module("druks.services.tally")
    service_registry.register(module.Tally)
    return module


@pytest.fixture
def tally_api(monkeypatch):
    """Tally: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(tally, monkeypatch):
    card = SimpleNamespace(
        identity={"email": "ana@example.com"}, secrets={"api_key": KEY, "webhook_secret": SECRET}
    )
    monkeypatch.setattr(tally.Tally, "get", AsyncMock(return_value=card))
    return await tally.Tally.get_client()


async def test_the_card_names_the_tally_user_of_the_api_key(tally, tally_api):
    user = {"id": "user-1", "fullName": "Ana Lima", "email": "ana@example.com"}
    tally_api.answers = [httpx.Response(200, json=user)]
    settings = tally.Tally.settings_model(api_key=KEY, webhook_secret=SECRET)

    assert await tally.Tally.verify(settings) == {"email": "ana@example.com"}

    [request] = tally_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/users/me"))


async def test_the_card_refuses_a_key_that_tally_does_not_accept(tally, tally_api):
    tally_api.answers = [httpx.Response(401, content=b'{"message":"Unauthorized"}')]
    settings = tally.Tally.settings_model(api_key=KEY, webhook_secret=SECRET)

    with pytest.raises(ServiceConnectError) as raised:
        await tally.Tally.verify(settings)

    assert str(raised.value) == (
        f'Tally answered GET {API}/users/me with HTTP 401: {{"message":"Unauthorized"}}'
    )


async def test_the_card_refuses_a_key_when_tally_gives_no_answer(tally, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    settings = tally.Tally.settings_model(api_key=KEY, webhook_secret=SECRET)

    with pytest.raises(ServiceConnectError) as raised:
        await tally.Tally.verify(settings)

    assert str(raised.value) == "Druks could not reach Tally. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_tally_the_api_key_and_the_version_of_the_api(client, tally_api):
    set_endpoint("https://druks.example")
    form = {**LEADS, "settings": {"language": "en"}, "blocks": []}
    webhook = {
        "id": "webhook-1",
        "url": "https://druks.example/_external/tally/events/",
        "eventTypes": ["FORM_RESPONSE"],
        "isEnabled": True,
        "createdAt": "2026-12-12T10:00:00.000Z",
    }
    tally_api.answers = [
        listed(LEADS, page=1, has_more=True),
        listed(CONTACT, page=2, has_more=False),
        httpx.Response(200, json=form),
        httpx.Response(201, json=webhook),
        httpx.Response(204),
    ]

    assert await client.list_forms() == [LEADS, CONTACT]
    assert await client.get_form("VwbNEw") == form
    assert await client.create_webhook("VwbNEw") == webhook
    # The client quotes an id, so that no id reaches another path of Tally.
    await client.delete_webhook("../forms/VwbNEw")

    assert [(request.method, request.url) for request in tally_api.requests] == [
        ("GET", httpx.URL(f"{API}/forms", params={"page": 1, "limit": 500})),
        ("GET", httpx.URL(f"{API}/forms", params={"page": 2, "limit": 500})),
        ("GET", httpx.URL(f"{API}/forms/VwbNEw")),
        ("POST", httpx.URL(f"{API}/webhooks")),
        ("DELETE", httpx.URL(f"{API}/webhooks/..%2Fforms%2FVwbNEw")),
    ]
    assert {
        (request.headers["Authorization"], request.headers["tally-version"])
        for request in tally_api.requests
    } == {(f"Bearer {KEY}", "2025-02-01")}
    assert json.loads(tally_api.requests[3].content) == {
        "formId": "VwbNEw",
        "url": "https://druks.example/_external/tally/events/",
        "eventTypes": ["FORM_RESPONSE"],
        "signingSecret": SECRET,
    }


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(404, content=b'{"message":"Form not found"}'),
            'HTTP 404: {"message":"Form not found"}',
        ),
        (httpx.Response(502), "HTTP 502: Bad Gateway"),
    ],
    ids=["tally error", "no body"],
)
async def test_a_refused_call_raises_the_answer_of_tally(tally, client, tally_api, answer, reason):
    tally_api.answers = [answer]

    with pytest.raises(tally.TallyError) as raised:
        await client.get_form("VwbNEw")

    assert str(raised.value) == f"Tally answered GET {API}/forms/VwbNEw with {reason}"
