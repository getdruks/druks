import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.brevo.com/v3"
KEY = "secret-brevo-api-key"
SEND_KEY = UUID("5f0c8a3e-9d1b-4e7a-b2c6-1a8f3d4e5b6c")
ANA = {
    "id": 42,
    "email": "ana+news@example.com",
    "emailBlacklisted": True,
    "smsBlacklisted": False,
    "listIds": [7],
    "attributes": {"FIRSTNAME": "Ana"},
}
EMAIL = {
    "sender": {"name": "Acme", "email": "hello@acme.example"},
    "to": [{"email": "ana@example.com", "name": "Ana"}],
    "subject": "Your order",
    "htmlContent": "<p>Your order 1042 has shipped.</p>",
    "textContent": "Your order 1042 has shipped.",
    "headers": {"X-Mailin-custom": "order:1042"},
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: newsletter
workflows:
  - name: find_contact
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s https://api.brevo.com/v3/contacts/ana%40example.com \\
            -H "api-key: $BREVO_API_KEY"
        secrets: [brevo.api_key]
"""


@pytest.fixture
def brevo(declared_services):
    # No app of the suite uses Brevo, so only the tests that need it declare it.
    module = import_module("druks.services.brevo")
    service_registry.register(module.Brevo)
    return module


@pytest.fixture
def brevo_api(monkeypatch):
    """Brevo: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(brevo, monkeypatch):
    card = SimpleNamespace(
        identity={"company_name": "Acme", "email": "ops@acme.example"}, secrets={"api_key": KEY}
    )
    monkeypatch.setattr(brevo.Brevo, "get", AsyncMock(return_value=card))
    return await brevo.Brevo.get_client()


async def test_the_card_names_the_company_and_the_login_email_of_the_account(brevo, brevo_api):
    account = {
        "organization_id": "6658b7b1c1f0a2c3d4e5f607",
        "user_id": 1234567,
        "enterprise": False,
        "companyName": "Acme",
        "email": "ops@acme.example",
        "firstName": "Ana",
        "lastName": "Lima",
        "plan": [{"type": "free", "credits": 300, "creditsType": "sendLimit"}],
        "relay": {"enabled": True, "data": {"userName": "ops@acme.example"}},
    }
    brevo_api.answers = [httpx.Response(200, json=account)]

    assert await brevo.Brevo.verify(brevo.Brevo.settings_model(api_key=KEY)) == {
        "company_name": "Acme",
        "email": "ops@acme.example",
    }

    [request] = brevo_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/account")
    assert request.headers["api-key"] == KEY


async def test_the_card_refuses_a_key_that_brevo_does_not_accept(brevo, brevo_api):
    brevo_api.answers = [
        httpx.Response(401, json={"code": "unauthorized", "message": "Key not found"})
    ]

    with pytest.raises(ServiceConnectError) as raised:
        await brevo.Brevo.verify(brevo.Brevo.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Brevo answered GET {API}/account with HTTP 401: unauthorized: Key not found"
    )


async def test_the_card_refuses_a_key_when_brevo_gives_no_answer(brevo, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await brevo.Brevo.verify(brevo.Brevo.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Brevo. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_brevo_its_json_with_the_api_key(client, brevo_api):
    upsert = {
        "email": "ana+news@example.com",
        "attributes": {"FIRSTNAME": "Ana"},
        "listIds": [7],
        "updateEnabled": True,
    }
    lists = {"listIds": [8], "unlinkListIds": [7]}
    sent = {"messageId": "<202612121030.12345678901@smtp-relay.mailin.fr>"}
    brevo_api.answers = [
        httpx.Response(200, json=ANA),
        # Brevo answers an upsert of a contact that exists, and an update, with no content.
        httpx.Response(204),
        httpx.Response(204),
        httpx.Response(201, json=sent),
    ]

    assert await client.get_contact("ana+news@example.com") == ANA
    assert await client.create_contact(upsert) == {}
    await client.update_contact(42, lists)
    assert await client.send_email(EMAIL, idempotency_key=SEND_KEY) == sent

    assert [(request.method, request.url) for request in brevo_api.requests] == [
        ("GET", httpx.URL(f"{API}/contacts/ana%2Bnews%40example.com")),
        ("POST", httpx.URL(f"{API}/contacts")),
        ("PUT", httpx.URL(f"{API}/contacts/42")),
        ("POST", httpx.URL(f"{API}/smtp/email")),
    ]
    assert {request.headers["api-key"] for request in brevo_api.requests} == {KEY}
    _, *written = brevo_api.requests
    assert [json.loads(request.content) for request in written] == [
        upsert,
        lists,
        {
            **EMAIL,
            "headers": {
                "X-Mailin-custom": "order:1042",
                "idempotencyKey": "5f0c8a3e-9d1b-4e7a-b2c6-1a8f3d4e5b6c",
            },
        },
    ]


@pytest.mark.parametrize(
    ("answer", "code", "reason"),
    [
        (
            httpx.Response(
                400, json={"code": "invalid_parameter", "message": "Sender is not valid"}
            ),
            "invalid_parameter",
            "invalid_parameter: Sender is not valid",
        ),
        (
            httpx.Response(404, json={"message": "Template ID does not exist"}),
            "",
            "Template ID does not exist",
        ),
        (httpx.Response(429, text="<html>Too many requests</html>"), "", "Too Many Requests"),
    ],
    ids=["invalid sender", "error with no code", "rate limit with no json"],
)
async def test_a_refused_send_raises_the_status_and_the_code_of_brevo(
    brevo, client, brevo_api, answer, code, reason
):
    brevo_api.answers = [answer]

    with pytest.raises(brevo.BrevoError) as raised:
        await client.send_email(EMAIL, idempotency_key=SEND_KEY)

    assert str(raised.value) == (
        f"Brevo answered POST {API}/smtp/email with HTTP {answer.status_code}: {reason}"
    )
    assert (raised.value.status_code, raised.value.code) == (answer.status_code, code)


def test_a_step_of_an_app_file_takes_the_api_key_of_brevo(brevo, tmp_path):
    app_file = tmp_path / "newsletter.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
