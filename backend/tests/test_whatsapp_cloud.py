import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.registry import service_registry
from druks.services import ServiceConnectError

PHONE_NUMBER_ID = "106540352242922"
PHONE_NUMBER = f"https://graph.facebook.com/v27.0/{PHONE_NUMBER_ID}"
TOKEN = "EAAJBsbCmS80BO4hZBf5xYKFaFW7kVMNxAWzIInZB7q1PuZCLiEqKh3gZDZD"


def refused(status: int, **error) -> httpx.Response:
    """Meta's error JSON."""
    return httpx.Response(
        status, json={"error": {"type": "OAuthException", "fbtrace_id": "Az8or2yhqkZ", **error}}
    )


@pytest.fixture
def whatsapp_cloud(declared_services):
    # No app of the suite uses WhatsApp Cloud, so only the tests that need it declare it.
    module = import_module("druks.services.whatsapp_cloud")
    service_registry.register(module.WhatsappCloud)
    return module


@pytest.fixture
def settings(whatsapp_cloud):
    return whatsapp_cloud.WhatsappCloud.settings_model(
        api_key=TOKEN, phone_number_id=PHONE_NUMBER_ID
    )


@pytest.fixture
def meta(monkeypatch):
    """Meta: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(whatsapp_cloud, monkeypatch):
    card = SimpleNamespace(
        identity={"phone_number_id": PHONE_NUMBER_ID}, secrets={"api_key": TOKEN}
    )
    monkeypatch.setattr(whatsapp_cloud.WhatsappCloud, "get", AsyncMock(return_value=card))
    return await whatsapp_cloud.WhatsappCloud.get_client()


async def test_the_card_names_the_phone_number_of_the_token(whatsapp_cloud, settings, meta):
    meta.answers = [
        httpx.Response(
            200,
            json={
                "display_phone_number": "+1 631-555-5555",
                "verified_name": "Jasper's Market",
                "id": PHONE_NUMBER_ID,
            },
        )
    ]

    assert await whatsapp_cloud.WhatsappCloud.verify(settings) == {
        "display_phone_number": "+1 631-555-5555",
        "verified_name": "Jasper's Market",
    }

    [request] = meta.requests
    assert request.url == httpx.URL(
        PHONE_NUMBER, params={"fields": "display_phone_number,verified_name"}
    )
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_card_refuses_a_token_that_meta_does_not_accept(whatsapp_cloud, settings, meta):
    meta.answers = [
        refused(401, message="Invalid OAuth access token - Cannot parse access token", code=190)
    ]

    with pytest.raises(ServiceConnectError) as raised:
        await whatsapp_cloud.WhatsappCloud.verify(settings)

    assert str(raised.value) == (
        f"WhatsApp Cloud answered GET {PHONE_NUMBER} with HTTP 401: Invalid OAuth access "
        "token - Cannot parse access token"
    )


async def test_the_card_refuses_a_token_when_meta_gives_no_answer(
    whatsapp_cloud, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await whatsapp_cloud.WhatsappCloud.verify(settings)

    assert str(raised.value) == "Druks could not reach WhatsApp Cloud. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_a_message_goes_from_the_phone_number_of_the_card_as_the_json_of_meta(client, meta):
    template = {
        "to": "+16505551234",
        "type": "template",
        "template": {
            "name": "order_shipped",
            "language": {"code": "en_US"},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": "Ana"}]}],
        },
    }
    sent = {
        "messaging_product": "whatsapp",
        "contacts": [{"input": "+16505551234", "wa_id": "16505551234"}],
        "messages": [{"id": "wamid.HBgLMTY1MDUwNzY1MjAVAgARGBI5QTNDQTVCM0Q0Q0Q2RTY3RTcA"}],
    }
    meta.answers = [httpx.Response(200, json=sent)]

    assert await client.send_message(template) == sent

    [request] = meta.requests
    assert (request.method, request.url) == ("POST", httpx.URL(f"{PHONE_NUMBER}/messages"))
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {"messaging_product": "whatsapp", **template}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(
                404,
                message="(#132001) Template name does not exist in the translation",
                code=132001,
                error_data={
                    "messaging_product": "whatsapp",
                    "details": "template name (order_shipped) does not exist in en_US",
                },
            ),
            "HTTP 404: (#132001) Template name does not exist in the translation: template "
            "name (order_shipped) does not exist in en_US",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["unknown template", "answer with no json"],
)
async def test_a_refused_send_raises_the_error_of_meta(
    whatsapp_cloud, client, meta, answer, reason
):
    meta.answers = [answer]

    with pytest.raises(whatsapp_cloud.WhatsappCloudError) as raised:
        await client.send_message({"to": "+16505551234", "type": "template", "template": {}})

    assert str(raised.value) == (
        f"WhatsApp Cloud answered POST {PHONE_NUMBER}/messages with {reason}"
    )
