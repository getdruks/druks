import json
import traceback
from email.parser import BytesParser
from email.policy import default
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import httpx
import pytest
from conftest import connect_service
from druks.registry import service_registry
from druks.services import ServiceConnectError
from druks.testing import make_settings

TOKEN = "123456:secret-telegram-token"
API = f"https://api.telegram.org/bot{TOKEN}"
CARD = {"api_key": TOKEN, "webhook_secret": "secret-1"}
ANA = {"id": 99, "is_bot": False, "first_name": "Ana"}
MESSAGE = {
    "message_id": 7,
    "from": ANA,
    "chat": {"id": 42, "type": "private", "first_name": "Ana"},
    "date": 1765530000,
    "text": "Hello",
}
CALLBACK_QUERY = {
    "id": "query-1",
    "from": ANA,
    "message": MESSAGE,
    "chat_instance": "instance-1",
    "data": "approve",
}
INLINE_QUERY = {"id": "query-2", "from": ANA, "query": "report", "offset": ""}
PARSE_ERROR = "Bad Request: can't parse entities: Can't find end of Bold entity at byte offset 0"


def answered(result) -> httpx.Response:
    """Telegram's answer to a call that it accepts."""
    return httpx.Response(200, json={"ok": True, "result": result})


def refused(status: int, description: str) -> httpx.Response:
    """Telegram's answer to a call that it refuses."""
    return httpx.Response(
        status, json={"ok": False, "error_code": status, "description": description}
    )


def read_form(request: httpx.Request) -> dict:
    """The fields of a multipart form: the text of each field, and the name and the bytes of
    each file."""
    form = BytesParser(policy=default).parsebytes(
        f"Content-Type: {request.headers['Content-Type']}\r\n\r\n".encode() + request.content
    )
    fields = {}
    for part in form.iter_parts():
        content = part.get_payload(decode=True)
        name = part.get_param("name", header="content-disposition")
        fields[name] = (part.get_filename(), content) if part.get_filename() else content.decode()
    return fields


@pytest.fixture
def telegram(declared_services):
    # No app of the suite uses Telegram, so only the tests that need it declare it.
    module = import_module("druks.services.telegram")
    service_registry.register(module.Telegram)
    return module


@pytest.fixture
def webhooks(telegram):
    return import_module("druks.services.telegram.webhooks")


@pytest.fixture
def telegram_api(monkeypatch):
    """Telegram: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(telegram, monkeypatch):
    card = SimpleNamespace(identity={"username": "acme_bot"}, secrets=CARD)
    monkeypatch.setattr(telegram.Telegram, "get", AsyncMock(return_value=card))
    return await telegram.Telegram.get_client()


@pytest.fixture
def published(monkeypatch):
    """The name and the fields of each event that Druks publishes."""
    events = []

    async def publish(_session, name, **fields):
        events.append((name, fields))

    monkeypatch.setattr("druks.signals.publish", publish)
    return events


async def test_the_card_names_the_bot_of_the_token(telegram, telegram_api):
    bot = {"id": 123456, "is_bot": True, "first_name": "Acme", "username": "acme_bot"}
    telegram_api.answers = [answered(bot)]

    settings = telegram.Telegram.settings_model(**CARD)
    assert await telegram.Telegram.verify(settings) == {"username": "acme_bot"}

    [request] = telegram_api.requests
    assert (request.method, str(request.url)) == ("POST", f"{API}/getMe")


async def test_the_card_refuses_a_token_that_telegram_does_not_accept(telegram, telegram_api):
    telegram_api.answers = [refused(401, "Unauthorized")]

    with pytest.raises(ServiceConnectError) as raised:
        await telegram.Telegram.verify(telegram.Telegram.settings_model(**CARD))

    assert str(raised.value) == "Telegram answered getMe with HTTP 401: Unauthorized"


async def test_each_call_sends_telegram_its_parameters_with_the_token_of_the_bot(
    client, telegram_api, monkeypatch
):
    settings = SimpleNamespace(urls=SimpleNamespace(webhook_base="https://hooks.example"))
    monkeypatch.setattr("druks.services.telegram.client.get_settings", lambda: settings)
    edited = {**MESSAGE, "text": "Hello again", "edit_date": 1765530060}
    document = {**MESSAGE, "message_id": 8, "document": {"file_id": "file-1"}}
    telegram_api.answers = [
        answered(MESSAGE),
        answered(edited),
        answered(document),
        answered(True),
        answered(True),
    ]
    content = b"a,b\n1,2\n"
    reply = {"caption": "Q3", "reply_parameters": {"message_id": 7}}

    assert await client.send_message(42, "Hello", {"parse_mode": "HTML"}) == MESSAGE
    assert await client.edit_message_text(42, 7, "Hello again") == edited
    assert await client.send_document(42, "report.csv", content, reply) == document
    await client.set_webhook(["message", "callback_query"], {"drop_pending_updates": True})
    await client.delete_webhook()

    assert [(request.method, str(request.url)) for request in telegram_api.requests] == [
        ("POST", f"{API}/sendMessage"),
        ("POST", f"{API}/editMessageText"),
        ("POST", f"{API}/sendDocument"),
        ("POST", f"{API}/setWebhook"),
        ("POST", f"{API}/deleteWebhook"),
    ]
    sent, edit, uploaded, registered, deleted = telegram_api.requests
    assert [json.loads(request.content) for request in (sent, edit, registered, deleted)] == [
        {"parse_mode": "HTML", "chat_id": 42, "text": "Hello"},
        {"chat_id": 42, "message_id": 7, "text": "Hello again"},
        {
            "drop_pending_updates": True,
            "url": "https://hooks.example/_external/telegram/updates/",
            "allowed_updates": ["message", "callback_query"],
            "secret_token": "secret-1",
        },
        {},
    ]
    assert read_form(uploaded) == {
        "caption": "Q3",
        "reply_parameters": '{"message_id": 7}',
        "chat_id": "42",
        "document": ("report.csv", content),
    }


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (refused(400, PARSE_ERROR), f"HTTP 400: {PARSE_ERROR}"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["telegram error", "no json"],
)
async def test_a_refused_call_raises_the_description_of_telegram(
    telegram, client, telegram_api, answer, reason
):
    telegram_api.answers = [answer]

    with pytest.raises(telegram.TelegramError) as raised:
        await client.send_message(42, "*Hello", {"parse_mode": "MarkdownV2"})

    assert str(raised.value) == f"Telegram answered sendMessage with {reason}"


async def test_a_call_that_reaches_no_telegram_keeps_the_token_out_of_its_error(
    telegram, client, monkeypatch
):
    async def fail(self, request):
        raise httpx.ConnectError(f"Could not connect to {request.url}", request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(telegram.TelegramError) as raised:
        await client.send_message(42, "Hello")

    assert str(raised.value) == "Druks could not reach Telegram for sendMessage: ConnectError"
    assert TOKEN not in "".join(traceback.format_exception(raised.value))


async def test_an_update_with_another_secret_token_is_not_authentic(tmp_path, druks_db, webhooks):
    await connect_service("telegram", identity={"username": "acme_bot"}, secrets=CARD)
    updates = webhooks.TelegramUpdates(
        request=SimpleNamespace(headers={"x-telegram-bot-api-secret-token": "secret-2"}),
        kwargs={},
        settings=make_settings(tmp_path),
    )

    assert not await updates.request_is_authentic()


@pytest.mark.parametrize(
    ("update", "facts"),
    [
        (
            {"update_id": 10, "message": MESSAGE},
            {"update_type": "message", "chat_id": 42, "message_id": 7},
        ),
        (
            {"update_id": 11, "callback_query": CALLBACK_QUERY},
            {"update_type": "callback_query", "chat_id": 42, "message_id": 7},
        ),
        (
            {"update_id": 12, "inline_query": INLINE_QUERY},
            {"update_type": "inline_query", "chat_id": None, "message_id": None},
        ),
    ],
    ids=["message", "callback query", "inline query"],
)
async def test_an_update_publishes_its_chat_and_its_message(
    tmp_path, webhooks, published, update, facts
):
    updates = webhooks.TelegramUpdates(
        request=SimpleNamespace(headers={}), kwargs={}, settings=make_settings(tmp_path)
    )
    updates.raw_body = json.dumps(update).encode()

    await getattr(updates, f"on_{updates.get_action()}")()

    assert published == [
        ("telegram.update_received", {"update_id": update["update_id"], **facts, "update": update})
    ]


async def test_each_update_that_telegram_sends_to_the_registered_webhook_publishes_once(
    druks_db, druks_client, telegram, webhooks, telegram_api, published
):
    await connect_service("telegram", identity={"username": "acme_bot"}, secrets=CARD)
    telegram_api.answers = [answered(True)]
    await (await telegram.Telegram.get_client()).set_webhook(["message"])
    [registered] = telegram_api.requests
    webhook = json.loads(registered.content)
    headers = {"X-Telegram-Bot-Api-Secret-Token": webhook["secret_token"]}
    update = {"update_id": 10, "message": MESSAGE}

    answers = [
        await druks_client.post(urlsplit(webhook["url"]).path, json=update, headers=headers)
        for _ in range(2)
    ]

    assert [answer.json() for answer in answers] == [
        {"accepted": True},
        {"accepted": False, "duplicate": True},
    ]
    assert [fields["update_id"] for _, fields in published] == [10]
