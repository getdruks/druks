import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import set_endpoint
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError
from pydantic import ValidationError

API = "https://api.typeform.com"
# The host of the card of the client: an account of the EU Responses Data Center.
EU_API = "https://api.typeform.eu"
RESPONSES = f"{EU_API}/forms/lT4Z3j/responses"
TOKEN = "tfp_secret-typeform-token"
SECRET = "webhook-signing-secret"
APP_FILE = """
apiVersion: druks/v1
kind: App
name: surveys
workflows:
  - name: read_form
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s "https://$TYPEFORM_API_HOST/forms/lT4Z3j" \\
            -H "Authorization: Bearer $TYPEFORM_API_KEY"
        secrets: [typeform.api_key]
"""
FORM = {
    "id": "lT4Z3j",
    "title": "Leads",
    "fields": [
        {"id": "SMEUb7VJz92Q", "ref": "name", "title": "What is your name?", "type": "short_text"}
    ],
    "hidden": ["utm_campaign"],
    "_links": {
        "display": "https://acme.typeform.com/to/lT4Z3j",
        "responses": "https://api.typeform.eu/forms/lT4Z3j/responses",
    },
}


def response(token: str) -> dict:
    """One response of the form, as the Responses API gives it."""
    return {
        "token": token,
        "response_id": token,
        "landed_at": "2026-12-12T15:00:00Z",
        "submitted_at": "2026-12-12T15:01:12Z",
        "hidden": {"utm_campaign": "newsletter"},
        "answers": [
            {
                "type": "text",
                "text": "Ana Lima",
                "field": {"id": "SMEUb7VJz92Q", "type": "short_text", "ref": "name"},
            }
        ],
    }


def listed(*responses) -> httpx.Response:
    """One page of the responses of the form."""
    return httpx.Response(
        200, json={"total_items": len(responses), "page_count": 1, "items": list(responses)}
    )


@pytest.fixture
def typeform(declared_services):
    # No app of the suite uses Typeform, so only the tests that need it declare it.
    module = import_module("druks.services.typeform")
    service_registry.register(module.Typeform)
    return module


@pytest.fixture
def typeform_api(monkeypatch):
    """Typeform: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(typeform):
    return typeform.Typeform.settings_model(api_key=TOKEN, webhook_secret=SECRET)


@pytest.fixture
async def client(typeform, monkeypatch):
    card = SimpleNamespace(
        identity={"api_host": "api.typeform.eu", "alias": "ana", "email": "ana@example.com"},
        secrets={"api_key": TOKEN, "webhook_secret": SECRET},
    )
    monkeypatch.setattr(typeform.Typeform, "get", AsyncMock(return_value=card))
    return await typeform.Typeform.get_client()


async def test_the_card_names_the_account_of_the_token_at_the_api_host_of_the_card(
    typeform, typeform_api
):
    account = {"alias": "ana", "email": "ana@example.com", "language": "en"}
    typeform_api.answers = [httpx.Response(200, json=account)]
    settings = typeform.Typeform.settings_model(
        api_host="api.eu.typeform.com", api_key=TOKEN, webhook_secret=SECRET
    )

    assert await typeform.Typeform.verify(settings) == {
        "alias": "ana",
        "email": "ana@example.com",
    }

    [request] = typeform_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL("https://api.eu.typeform.com/me"))
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    "api_host",
    ["https://api.typeform.com", "api.typeform.com.evil.example", "api.typeform.com/me#"],
    ids=["address", "other host", "path"],
)
def test_the_card_refuses_an_api_host_that_is_not_one_of_typeform(typeform, api_host):
    with pytest.raises(ValidationError, match="The API host must be one of api.typeform.com"):
        typeform.Typeform.settings_model(api_host=api_host, api_key=TOKEN, webhook_secret=SECRET)


async def test_the_card_refuses_a_token_that_typeform_does_not_accept(
    typeform, settings, typeform_api
):
    refused = {"code": "UNAUTHORIZED", "description": "The access token is incorrect."}
    typeform_api.answers = [httpx.Response(401, json=refused)]

    with pytest.raises(ServiceConnectError) as raised:
        await typeform.Typeform.verify(settings)

    assert str(raised.value) == (
        f"Typeform answered GET {API}/me with HTTP 401: UNAUTHORIZED: The access token is "
        "incorrect."
    )


async def test_the_card_refuses_a_token_when_typeform_gives_no_answer(
    typeform, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await typeform.Typeform.verify(settings)

    assert str(raised.value) == "Druks could not reach Typeform. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_typeform_its_json_with_the_token(client, typeform_api):
    set_endpoint("https://druks.example")
    ana = response("a3a12ec67a1365927098a606107fac15")
    webhook = {
        "id": "yRtagDm8AT",
        "form_id": "lT4Z3j",
        "tag": "druks",
        "url": "https://druks.example/_external/typeform/events/",
        "enabled": True,
        "verify_ssl": True,
        "event_types": {"form_response": True},
        "created_at": "2026-12-12T10:00:00.000Z",
        "updated_at": "2026-12-12T10:00:00.000Z",
    }
    typeform_api.answers = [
        httpx.Response(200, json=FORM),
        listed(ana),
        httpx.Response(200, json={**webhook, "secret": SECRET}),
        httpx.Response(204),
    ]
    since = {"since": "2026-12-01T00:00:00Z"}

    assert await client.get_form("lT4Z3j") == FORM
    assert await client.list_responses("lT4Z3j", since) == [ana]
    assert await client.create_webhook("lT4Z3j", "druks") == webhook
    # The client quotes a tag, so that no tag reaches another path of Typeform.
    await client.delete_webhook("lT4Z3j", "../../me")

    assert [(request.method, request.url) for request in typeform_api.requests] == [
        ("GET", httpx.URL(f"{EU_API}/forms/lT4Z3j")),
        ("GET", httpx.URL(RESPONSES, params=since)),
        ("PUT", httpx.URL(f"{EU_API}/forms/lT4Z3j/webhooks/druks")),
        ("DELETE", httpx.URL(f"{EU_API}/forms/lT4Z3j/webhooks/..%2F..%2Fme")),
    ]
    assert {request.headers["Authorization"] for request in typeform_api.requests} == {
        f"Bearer {TOKEN}"
    }
    assert json.loads(typeform_api.requests[2].content) == {
        "url": "https://druks.example/_external/typeform/events/",
        "enabled": True,
        "event_types": {"form_response": True},
        "secret": SECRET,
        "verify_ssl": True,
    }


async def test_a_response_page_keeps_the_requested_size_order_and_cursor(client, typeform_api):
    params = {"after": "first", "page_size": 2, "sort": "submitted_at,asc"}
    second = response("second")
    third = response("third")
    typeform_api.answers = [listed(second, third)]

    assert await client.list_responses("lT4Z3j", params) == [second, third]

    [request] = typeform_api.requests
    assert request.url == httpx.URL(RESPONSES, params=params)


@pytest.mark.parametrize("value", ["", ".", ".."])
async def test_a_webhook_requires_a_form_id_and_a_tag(typeform, client, typeform_api, value):
    for call in (client.create_webhook, client.delete_webhook):
        with pytest.raises(typeform.TypeformError, match="form ID"):
            await call(value, "druks")
        with pytest.raises(typeform.TypeformError, match="tag"):
            await call("lT4Z3j", value)

    assert not typeform_api.requests


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                404, json={"code": "NOT_EXISTING_ID", "description": "Form lT4Z3j not found."}
            ),
            "HTTP 404: NOT_EXISTING_ID: Form lT4Z3j not found.",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["deleted form", "answer with no json"],
)
async def test_a_refused_call_raises_the_error_of_typeform(
    typeform, client, typeform_api, answer, reason
):
    typeform_api.answers = [answer]

    with pytest.raises(typeform.TypeformError) as raised:
        await client.get_form("lT4Z3j")

    assert str(raised.value) == f"Typeform answered GET {EU_API}/forms/lT4Z3j with {reason}"


def test_a_step_of_an_app_file_takes_the_token_of_typeform(typeform, tmp_path):
    app_file = tmp_path / "surveys.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
