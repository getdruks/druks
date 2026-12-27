import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import ServiceConnectError, ServiceStoppedError

API = "https://api.resend.com"
KEY = "re_secret_resend_key"
DOMAINS = {"object": "list", "has_more": False, "data": []}
EMAIL = {
    "from": "Acme <billing@acme.example>",
    "to": ["ana@example.com"],
    "subject": "Your invoice",
    "html": "<p>Your invoice is attached.</p>",
    "text": "Your invoice is attached.",
    "attachments": [{"filename": "invoice.pdf", "content": "JVBERi0xLjcK"}],
}
REUSED_KEY = (
    "This idempotency key has been used with this HTTP method and endpoint within the last "
    "24 hours, but the request body was modified and doesn't match the original request."
)


def refused(status: int, name: str, message: str) -> httpx.Response:
    """Resend's error JSON."""
    return httpx.Response(status, json={"statusCode": status, "message": message, "name": name})


@pytest.fixture
def resend(declared_services):
    # No app of the suite uses Resend, so only the tests that need it declare it.
    return import_module("druks.services.resend")


@pytest.fixture
def resend_api(monkeypatch):
    """Resend: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(resend, monkeypatch):
    card = SimpleNamespace(identity={"permission": "sending_access"}, secrets={"api_key": KEY})
    monkeypatch.setattr(resend.Resend, "get", AsyncMock(return_value=card))
    return await resend.Resend.get_client()


@pytest.mark.parametrize(
    ("answer", "permission"),
    [
        (httpx.Response(200, json=DOMAINS), "full_access"),
        (
            refused(401, "restricted_api_key", "This API key is restricted to only send emails."),
            "sending_access",
        ),
    ],
    ids=["full access", "sending access"],
)
async def test_the_card_keeps_the_permission_of_the_api_key(resend, resend_api, answer, permission):
    resend_api.answers = [answer]

    assert await resend.Resend.verify(resend.Resend.settings_model(api_key=KEY)) == {
        "permission": permission
    }

    [request] = resend_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/domains?limit=1")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(400, "validation_error", "API key is invalid"),
            "HTTP 400: validation_error: API key is invalid",
        ),
        (
            refused(403, "restricted_api_key", "API key is not active"),
            "HTTP 403: restricted_api_key: API key is not active",
        ),
    ],
    ids=["invalid key", "inactive key"],
)
async def test_the_card_refuses_a_key_that_resend_does_not_accept(
    resend, resend_api, answer, reason
):
    resend_api.answers = [answer]

    with pytest.raises(ServiceStoppedError) as raised:
        await resend.Resend.verify(resend.Resend.settings_model(api_key=KEY))

    assert str(raised.value) == f"Resend answered GET {API}/domains with {reason}"


async def test_the_card_refuses_a_key_when_resend_gives_no_answer(resend, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await resend.Resend.verify(resend.Resend.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Resend. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_a_send_posts_the_email_with_the_api_key_and_its_idempotency_key(client, resend_api):
    sent = {"id": "49a3999c-0ce1-4ea6-ab68-afcd6dc2e794"}
    resend_api.answers = [httpx.Response(200, json=sent)]

    assert await client.send_email(EMAIL, idempotency_key="invoice/42") == sent

    [request] = resend_api.requests
    assert (request.method, str(request.url)) == ("POST", f"{API}/emails")
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert request.headers["Idempotency-Key"] == "invoice/42"
    assert json.loads(request.content) == EMAIL


@pytest.mark.parametrize(
    ("answer", "name", "reason"),
    [
        (
            refused(409, "invalid_idempotent_request", REUSED_KEY),
            "invalid_idempotent_request",
            f"invalid_idempotent_request: {REUSED_KEY}",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "", "Bad Gateway"),
    ],
    ids=["key of another email", "answer with no json"],
)
async def test_a_refused_send_raises_the_status_and_the_error_of_resend(
    resend, client, resend_api, answer, name, reason
):
    resend_api.answers = [answer]

    with pytest.raises(resend.ResendError) as raised:
        await client.send_email(EMAIL, idempotency_key="invoice/42")

    assert str(raised.value) == (
        f"Resend answered POST {API}/emails with HTTP {answer.status_code}: {reason}"
    )
    assert (raised.value.status_code, raised.value.name) == (answer.status_code, name)
