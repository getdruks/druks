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

API = "https://api.intercom.io"
TOKEN = "secret-intercom-token"
CONVERSATION = {
    "type": "conversation",
    "id": "1911149811",
    "state": "open",
    "contacts": {
        "type": "contact.list",
        "contacts": [{"type": "contact", "id": "6657adc96abd0167d9419d1c"}],
    },
}
NOTE = {"message_type": "note", "type": "admin", "admin_id": "991267459", "body": "Refund sent."}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: support
workflows:
  - name: list_open_conversations
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s -X POST https://api.intercom.io/conversations/search \\
            -H "Authorization: Bearer $INTERCOM_API_KEY" \\
            -H "Intercom-Version: 2.18" \\
            -H "Content-Type: application/json" \\
            -d '{"query": {"field": "state", "operator": "=", "value": "open"}}'
        secrets: [intercom.api_key]
"""


def found(*conversations, starting_after="") -> httpx.Response:
    """One page of a search of Intercom."""
    pages = {"type": "pages", "per_page": 150}
    if starting_after:
        pages["next"] = {"page": 2, "starting_after": starting_after}
    body = {"type": "conversation.list", "conversations": list(conversations), "pages": pages}
    return httpx.Response(200, json=body)


def refused(status: int, code: str, message: str) -> httpx.Response:
    """Intercom's error JSON."""
    body = {
        "type": "error.list",
        "request_id": "request-1",
        "errors": [{"code": code, "message": message}],
    }
    return httpx.Response(status, json=body)


@pytest.fixture
def intercom(declared_services):
    # No app of the suite uses Intercom, so only the tests that need it declare it.
    module = import_module("druks.services.intercom")
    service_registry.register(module.Intercom)
    return module


@pytest.fixture
def intercom_api(monkeypatch):
    """Intercom: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(intercom, monkeypatch):
    card = SimpleNamespace(
        identity={"workspace_name": "Acme", "region": "EU"}, secrets={"api_key": TOKEN}
    )
    monkeypatch.setattr(intercom.Intercom, "get", AsyncMock(return_value=card))
    return await intercom.Intercom.get_client()


async def test_the_card_names_the_workspace_and_its_region(intercom, intercom_api):
    # Intercom routes a request on its US host to a workspace in Europe too.
    admin = {
        "type": "admin",
        "id": "991267459",
        "name": "Ana Lima",
        "app": {"type": "app", "id_code": "acme1234", "name": "Acme", "region": "EU"},
    }
    intercom_api.answers = [httpx.Response(200, json=admin)]

    assert await intercom.Intercom.verify(intercom.Intercom.settings_model(api_key=TOKEN)) == {
        "workspace_name": "Acme",
        "region": "EU",
    }

    [request] = intercom_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/me")


async def test_the_card_refuses_a_token_that_intercom_does_not_accept(intercom, intercom_api):
    intercom_api.answers = [refused(401, "unauthorized", "Access Token Invalid")]

    with pytest.raises(ServiceConnectError) as raised:
        await intercom.Intercom.verify(intercom.Intercom.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Intercom answered GET {API}/me with HTTP 401: unauthorized: Access Token Invalid"
    )


async def test_the_card_refuses_a_token_when_intercom_gives_no_answer(
    intercom, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await intercom.Intercom.verify(intercom.Intercom.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Intercom. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_intercom_its_json_with_the_token_and_the_intercom_version(
    client, intercom_api
):
    contact = {"type": "contact", "id": "6657adc96abd0167d9419d1c", "email": "ana@example.com"}
    part = {"type": "conversation_part", "part_type": "note", "body": "<p>Refund sent.</p>"}
    replied = {**CONVERSATION, "conversation_parts": {"conversation_parts": [part]}}
    intercom_api.answers = [
        httpx.Response(200, json=CONVERSATION),
        httpx.Response(200, json=contact),
        httpx.Response(200, json=replied),
    ]

    assert await client.get_conversation("1911149811", {"display_as": "plaintext"}) == CONVERSATION
    assert await client.get_contact("6657adc96abd0167d9419d1c") == contact
    assert await client.reply("1911149811", NOTE) == replied

    assert [(request.method, request.url) for request in intercom_api.requests] == [
        ("GET", httpx.URL(f"{API}/conversations/1911149811", params={"display_as": "plaintext"})),
        ("GET", httpx.URL(f"{API}/contacts/6657adc96abd0167d9419d1c")),
        ("POST", httpx.URL(f"{API}/conversations/1911149811/reply")),
    ]
    assert {
        (request.headers["Authorization"], request.headers["Intercom-Version"])
        for request in intercom_api.requests
    } == {(f"Bearer {TOKEN}", "2.18")}
    assert json.loads(intercom_api.requests[2].content) == NOTE


async def test_a_search_follows_starting_after_until_intercom_gives_no_next_page(
    client, intercom_api
):
    search = {
        "query": {"field": "state", "operator": "=", "value": "open"},
        "sort": {"field": "updated_at", "order": "ascending"},
    }
    older = {**CONVERSATION, "id": "1911149810"}
    cursor = "WzE3MzQ1MzcyNDMwMDAsMV0="
    intercom_api.answers = [found(older, starting_after=cursor), found(CONVERSATION)]

    assert await client.search_conversations(search) == [older, CONVERSATION]

    assert [(request.method, str(request.url)) for request in intercom_api.requests] == [
        ("POST", f"{API}/conversations/search"),
        ("POST", f"{API}/conversations/search"),
    ]
    assert [json.loads(request.content) for request in intercom_api.requests] == [
        {**search, "pagination": {"per_page": 150}},
        {**search, "pagination": {"per_page": 150, "starting_after": cursor}},
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(429, "rate_limit_exceeded", "Exceeded rate limit of 167 in 10_seconds"),
            "HTTP 429: rate_limit_exceeded: Exceeded rate limit of 167 in 10_seconds",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["rate limit", "answer with no json"],
)
async def test_a_refused_call_raises_the_errors_of_intercom(
    intercom, client, intercom_api, answer, reason
):
    intercom_api.answers = [answer]

    with pytest.raises(intercom.IntercomError) as raised:
        await client.reply("1911149811", NOTE)

    assert str(raised.value) == (
        f"Intercom answered POST {API}/conversations/1911149811/reply with {reason}"
    )


def test_a_step_of_an_app_file_takes_the_access_token_of_intercom(intercom, tmp_path):
    app_file = tmp_path / "support.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
