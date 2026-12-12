import json
import logging
from email.parser import BytesParser
from email.policy import default
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://discord.com/api/v10"
TOKEN = "secret-discord-token"
CHANNEL_ID = "1100000000000000001"
MESSAGES = f"{API}/channels/{CHANNEL_ID}/messages"
NO_MENTIONS = {"parse": []}
QUESTION = {
    "id": "1200000000000000001",
    "channel_id": CHANNEL_ID,
    "author": {"id": "1300000000000000001", "username": "ana"},
    "content": "Is the report ready?",
}
REPLY = {
    "id": "1200000000000000002",
    "channel_id": CHANNEL_ID,
    "author": {"id": "1400000000000000001", "username": "acme_bot", "bot": True},
    "content": "Working on it.",
    "message_reference": {"type": 0, "channel_id": CHANNEL_ID, "message_id": QUESTION["id"]},
}
RATE_LIMITED = {
    "message": "You are being rate limited.",
    "retry_after": 0.62,
    "global": False,
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: standup
workflows:
  - name: post_standup
    runs: {onDemand: true}
    steps:
      - name: post
        run: |
          curl -s -X POST https://discord.com/api/v10/channels/1100000000000000001/messages \\
            -H "Authorization: Bot $DISCORD_API_KEY" \\
            -H "User-Agent: DiscordBot (https://druks.ai, 1.0)" \\
            -H "Content-Type: application/json" \\
            -d '{"content": "Standup starts now.", "allowed_mentions": {"parse": []}}'
        secrets: [discord.api_key]
"""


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
def discord(declared_services):
    # No app of the suite uses Discord, so only the tests that need it declare it.
    module = import_module("druks.services.discord")
    service_registry.register(module.Discord)
    return module


@pytest.fixture
def discord_api(monkeypatch):
    """Discord: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(discord, monkeypatch):
    card = SimpleNamespace(identity={"username": "acme_bot"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(discord.Discord, "get", AsyncMock(return_value=card))
    return await discord.Discord.get_client()


async def test_the_card_names_the_bot_of_the_token(discord, discord_api):
    bot = {
        "id": "1400000000000000001",
        "username": "acme_bot",
        "discriminator": "4821",
        "global_name": None,
        "bot": True,
    }
    discord_api.answers = [httpx.Response(200, json=bot)]

    assert await discord.Discord.verify(discord.Discord.settings_model(api_key=TOKEN)) == {
        "username": "acme_bot"
    }

    [request] = discord_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/users/@me"))
    assert request.headers["Authorization"] == f"Bot {TOKEN}"
    assert request.headers["User-Agent"].startswith("DiscordBot (https://druks.ai, ")


async def test_the_card_refuses_a_token_that_discord_does_not_accept(discord, discord_api):
    discord_api.answers = [httpx.Response(401, json={"message": "401: Unauthorized", "code": 0})]

    with pytest.raises(ServiceConnectError) as raised:
        await discord.Discord.verify(discord.Discord.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Discord answered GET {API}/users/@me with HTTP 401: "
        '{"message": "401: Unauthorized", "code": 0}'
    )


async def test_the_card_refuses_a_token_when_discord_gives_no_answer(discord, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bot {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await discord.Discord.verify(discord.Discord.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Discord. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_discord_its_json_with_the_token_of_the_bot(client, discord_api):
    reply = {
        "content": "Working on it, @everyone.",
        "message_reference": {"message_id": QUESTION["id"]},
    }
    ping = {
        "content": "<@1300000000000000001>, the report is ready.",
        "allowed_mentions": {"users": ["1300000000000000001"]},
    }
    edited = {**REPLY, "content": "Done.", "edited_timestamp": "2026-12-12T10:01:00.000000+00:00"}
    report = b"a,b\n1,2\n"
    discord_api.answers = [
        httpx.Response(200, json=[QUESTION]),
        httpx.Response(200, json=REPLY),
        httpx.Response(200, json=REPLY),
        httpx.Response(200, json=REPLY),
        httpx.Response(200, json=edited),
    ]

    page = {"after": "1199999999999999999", "limit": 100}
    files = [("report.csv", report)]
    assert await client.list_messages(CHANNEL_ID, page) == [QUESTION]
    assert await client.create_message(CHANNEL_ID, reply) == REPLY
    assert await client.create_message(CHANNEL_ID, ping) == REPLY
    assert await client.create_message(CHANNEL_ID, {"content": "The report"}, files=files) == REPLY
    # An id that an app passes cannot leave the path of its message.
    assert await client.edit_message(CHANNEL_ID, "../../users/@me", {"content": "Done."}) == edited

    assert [(request.method, request.url) for request in discord_api.requests] == [
        ("GET", httpx.URL(MESSAGES, params=page)),
        ("POST", httpx.URL(MESSAGES)),
        ("POST", httpx.URL(MESSAGES)),
        ("POST", httpx.URL(MESSAGES)),
        ("PATCH", httpx.URL(f"{MESSAGES}/..%2F..%2Fusers%2F%40me")),
    ]
    assert {request.headers["Authorization"] for request in discord_api.requests} == {
        f"Bot {TOKEN}"
    }
    listed, replied, pinged, uploaded, edit = discord_api.requests
    assert not listed.content
    assert [json.loads(request.content) for request in (replied, pinged, edit)] == [
        {"allowed_mentions": NO_MENTIONS, **reply},
        ping,
        {"allowed_mentions": NO_MENTIONS, "content": "Done."},
    ]
    form = read_form(uploaded)
    assert json.loads(form.pop("payload_json")) == {
        "allowed_mentions": NO_MENTIONS,
        "content": "The report",
    }
    assert form == {"files[0]": ("report.csv", report)}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(429, json=RATE_LIMITED),
            'HTTP 429: {"message": "You are being rate limited.", "retry_after": 0.62, '
            '"global": false}',
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["rate limit", "page with no json"],
)
async def test_a_refused_call_raises_the_error_json_of_discord(
    discord, client, discord_api, answer, reason
):
    discord_api.answers = [answer]

    with pytest.raises(discord.DiscordError) as raised:
        await client.create_message(CHANNEL_ID, {"content": "Hello"})

    assert str(raised.value) == f"Discord answered POST {MESSAGES} with {reason}"


def test_a_step_of_an_app_file_takes_the_bot_token_of_discord(discord, tmp_path):
    app_file = tmp_path / "standup.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
