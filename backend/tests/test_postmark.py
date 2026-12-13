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

API = "https://api.postmarkapp.com"
TOKEN = "secret-postmark-server-token"
MESSAGE_ID = "b7bc2f4a-e38e-4336-af7d-e6c392c2f817"
EMAIL = {
    "From": "Acme Billing <billing@acme.example>",
    "To": "ana@example.com",
    "Subject": "Your invoice",
    "HtmlBody": "<p>Your invoice is attached.</p>",
    "TextBody": "Your invoice is attached.",
    "Attachments": [
        {"Name": "invoice.pdf", "Content": "JVBERi0xLjcK", "ContentType": "application/pdf"}
    ],
}
WELCOME = {
    "From": "Acme <hello@acme.example>",
    "To": "ana@example.com",
    "TemplateAlias": "welcome",
    "TemplateModel": {"name": "Ana", "action_url": "https://acme.example/start"},
}
SENT = {
    "To": "ana@example.com",
    "SubmittedAt": "2026-12-12T10:00:00.0000000-05:00",
    "MessageID": MESSAGE_ID,
    "ErrorCode": 0,
    "Message": "OK",
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: receipts
workflows:
  - name: list_sent_emails
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://api.postmarkapp.com/messages/outbound?count=50&offset=0" \\
            -H "Accept: application/json" \\
            -H "X-Postmark-Server-Token: $POSTMARK_API_KEY"
        secrets: [postmark.api_key]
"""


def refused(status: int, error_code: int, message: str) -> httpx.Response:
    """Postmark's error JSON."""
    return httpx.Response(status, json={"ErrorCode": error_code, "Message": message})


@pytest.fixture
def postmark(declared_services):
    # No app of the suite uses Postmark, so only the tests that need it declare it.
    module = import_module("druks.services.postmark")
    service_registry.register(module.Postmark)
    return module


@pytest.fixture
def postmark_api(monkeypatch):
    """Postmark: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(postmark, monkeypatch):
    card = SimpleNamespace(identity={"server_name": "Druks"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(postmark.Postmark, "get", AsyncMock(return_value=card))
    return await postmark.Postmark.get_client()


async def test_the_card_names_the_server_of_the_token_and_its_type(postmark, postmark_api):
    server = {
        "ID": 1,
        "Name": "Druks",
        "ApiTokens": [TOKEN],
        "Color": "blue",
        "SmtpApiActivated": True,
        "RawEmailEnabled": False,
        "DeliveryType": "Sandbox",
        "ServerLink": "https://postmarkapp.com/servers/1/streams",
        "InboundAddress": "yourhash@inbound.postmarkapp.com",
    }
    postmark_api.answers = [httpx.Response(200, json=server)]

    assert await postmark.Postmark.verify(postmark.Postmark.settings_model(api_key=TOKEN)) == {
        "server_name": "Druks",
        "delivery_type": "Sandbox",
    }

    [request] = postmark_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/server")
    assert request.headers["X-Postmark-Server-Token"] == TOKEN


async def test_the_card_refuses_a_token_that_postmark_does_not_accept(postmark, postmark_api):
    message = (
        "The Server Token you provided in the X-Postmark-Server-Token request header was "
        "invalid. Please verify that you are using a valid token."
    )
    postmark_api.answers = [refused(401, 10, message)]

    with pytest.raises(ServiceConnectError) as raised:
        await postmark.Postmark.verify(postmark.Postmark.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Postmark answered GET {API}/server with HTTP 401: ErrorCode 10: {message}"
    )


async def test_the_card_refuses_a_token_when_postmark_gives_no_answer(
    postmark, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await postmark.Postmark.verify(postmark.Postmark.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Postmark. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_postmark_its_json_with_the_server_token(client, postmark_api):
    details = {
        "MessageID": MESSAGE_ID,
        "MessageStream": "outbound",
        "Status": "Sent",
        "Recipients": ["ana@example.com"],
        "MessageEvents": [
            {
                "Recipient": "ana@example.com",
                "Type": "Delivered",
                "ReceivedAt": "2026-12-12T10:00:02.0000000-05:00",
            }
        ],
    }
    postmark_api.answers = [
        httpx.Response(200, json=SENT),
        httpx.Response(200, json=SENT),
        httpx.Response(200, json=details),
    ]

    assert await client.send_email(EMAIL, message_stream="outbound") == SENT
    assert await client.send_email_with_template(WELCOME, message_stream="welcome") == SENT
    # An id that an app passes cannot leave the path of its message.
    assert await client.get_outbound_message("../server") == details

    assert [(request.method, str(request.url)) for request in postmark_api.requests] == [
        ("POST", f"{API}/email"),
        ("POST", f"{API}/email/withTemplate"),
        ("GET", f"{API}/messages/outbound/..%2Fserver/details"),
    ]
    assert {
        (request.headers["X-Postmark-Server-Token"], request.headers["Accept"])
        for request in postmark_api.requests
    } == {(TOKEN, "application/json")}
    *sent, read = postmark_api.requests
    assert not read.content
    assert [json.loads(request.content) for request in sent] == [
        {**EMAIL, "MessageStream": "outbound"},
        {**WELCOME, "MessageStream": "welcome"},
    ]


@pytest.mark.parametrize(
    ("answer", "error_code", "reason"),
    [
        (
            refused(422, 1235, "The stream provided does not exist on this server."),
            1235,
            "HTTP 422: ErrorCode 1235: The stream provided does not exist on this server.",
        ),
        (httpx.Response(429), None, "HTTP 429: Too Many Requests"),
    ],
    ids=["unknown stream", "rate limit with no json"],
)
async def test_a_refused_call_raises_the_status_and_the_error_code_of_postmark(
    postmark, client, postmark_api, answer, error_code, reason
):
    postmark_api.answers = [answer]

    with pytest.raises(postmark.PostmarkError) as raised:
        await client.send_email(EMAIL, message_stream="receipts")

    assert str(raised.value) == f"Postmark answered POST {API}/email with {reason}"
    assert (raised.value.status_code, raised.value.error_code) == (answer.status_code, error_code)


def test_a_step_of_an_app_file_takes_the_server_token_of_postmark(postmark, tmp_path):
    app_file = tmp_path / "receipts.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
