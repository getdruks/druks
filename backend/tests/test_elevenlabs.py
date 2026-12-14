import asyncio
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

API = "https://api.elevenlabs.io"
KEY = "sk_secret-elevenlabs-key"
VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"
MODEL_ID = "eleven_multilingual_v2"
FORMAT = "mp3_44100_128"
TEXT = "Your order has shipped."
SPEECH = f"{API}/v1/text-to-speech/{VOICE_ID}"
PAGE = {"page_size": 100, "include_total_count": False}
REQUEST_ID = "3c807fc4c3a1705f9638ecc764a91c01"
AUDIO = b"ID3\x04\x00\x00\x00\x00\x00\x00\xff\xf3\x84\xc4"
GEORGE = {"voice_id": VOICE_ID, "name": "George", "category": "premade"}
NARRATOR = {"voice_id": "c38kUX8pkfYO2kHyqfFy", "name": "Narrator", "category": "professional"}
MODEL = {
    "model_id": MODEL_ID,
    "name": "Eleven Multilingual v2",
    "can_do_text_to_speech": True,
    "maximum_text_length_per_request": 10000,
}
INVALID_API_KEY = {
    "type": "authentication_error",
    "code": "invalid_api_key",
    "message": "Invalid API key",
    "status": "invalid_api_key",
    "request_id": REQUEST_ID,
}
VOICE_NOT_FOUND = {
    "type": "not_found",
    "code": "voice_not_found",
    "message": "The specified voice ID does not exist.",
    "status": "voice_not_found",
    "request_id": REQUEST_ID,
}
# Some errors of ElevenLabs hold their code only in status.
QUOTA_EXCEEDED = {
    "status": "quota_exceeded",
    "message": "You have insufficient quota to complete the request.",
}
VALIDATION_ERROR = {
    "detail": [
        {"type": "enum", "loc": ["query", "output_format"], "input": "mp3_44100_999"},
        {
            "type": "string_too_long",
            "loc": ["body", "text"],
            "input": TEXT,
            "msg": f"Invalid {TEXT}",
        },
    ]
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: narration
workflows:
  - name: list_voices
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://api.elevenlabs.io/v2/voices?page_size=10" \\
            -H "xi-api-key: $ELEVENLABS_API_KEY"
        secrets: [elevenlabs.api_key]
"""


def refused(status: int, detail: dict) -> httpx.Response:
    """ElevenLabs' error JSON."""
    return httpx.Response(status, json={"detail": detail})


def listed(*voices, next_page_token: str = "") -> httpx.Response:
    """One page of the voices of ElevenLabs. ``has_more`` is false on the last page."""
    return httpx.Response(
        200,
        json={
            "voices": list(voices),
            "has_more": bool(next_page_token),
            "next_page_token": next_page_token or None,
        },
    )


@pytest.fixture
def elevenlabs(declared_services):
    # No app of the suite uses ElevenLabs, so only the tests that need it declare it.
    module = import_module("druks.services.elevenlabs")
    service_registry.register(module.Elevenlabs)
    return module


@pytest.fixture
def elevenlabs_api(monkeypatch):
    """ElevenLabs: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(elevenlabs, monkeypatch):
    card = SimpleNamespace(
        identity={"email": "voice@acme.example", "tier": "creator"}, secrets={"api_key": KEY}
    )
    monkeypatch.setattr(elevenlabs.Elevenlabs, "get", AsyncMock(return_value=card))
    return await elevenlabs.Elevenlabs.get_client()


async def test_the_card_names_the_user_of_the_key_and_the_tier_of_the_subscription(
    elevenlabs, elevenlabs_api
):
    user = {
        "user_id": "x6tbOyhYqHgVzB1bGcvXp1vnbYB2",
        "workspace_id": "f3b2c1d0e9a84b7c9d6e5f4a3b2c1d0e",
        "email": "voice@acme.example",
        "seat_type": "workspace_admin",
        "subscription": {"tier": "creator", "character_count": 1200, "character_limit": 100000},
    }
    elevenlabs_api.answers = [httpx.Response(200, json=user)]
    settings = elevenlabs.Elevenlabs.settings_model(api_key=KEY)

    assert await elevenlabs.Elevenlabs.verify(settings) == {
        "email": "voice@acme.example",
        "tier": "creator",
    }

    [request] = elevenlabs_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/v1/user")
    assert request.headers["xi-api-key"] == KEY


async def test_the_card_refuses_a_key_that_elevenlabs_does_not_accept(elevenlabs, elevenlabs_api):
    elevenlabs_api.answers = [refused(401, INVALID_API_KEY)]

    with pytest.raises(ServiceConnectError) as raised:
        await elevenlabs.Elevenlabs.verify(elevenlabs.Elevenlabs.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"ElevenLabs answered GET {API}/v1/user with HTTP 401: invalid_api_key: Invalid API key"
    )


async def test_the_card_refuses_a_key_when_elevenlabs_gives_no_answer(
    elevenlabs, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await elevenlabs.Elevenlabs.verify(elevenlabs.Elevenlabs.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach ElevenLabs. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_elevenlabs_its_request_with_the_api_key(client, elevenlabs_api):
    options = {
        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
        "previous_request_ids": ["5e1f0c2a9b8d4e7f6a3b2c1d0e9f8a7b"],
    }
    elevenlabs_api.answers = [
        listed(GEORGE),
        httpx.Response(200, json=[MODEL]),
        httpx.Response(200, content=AUDIO, headers={"request-id": REQUEST_ID}),
    ]

    assert await client.list_voices({"voice_type": "personal"}) == [GEORGE]
    assert await client.list_models() == [MODEL]
    speech = await client.create_speech(
        VOICE_ID, TEXT, options, model_id=MODEL_ID, output_format=FORMAT
    )

    assert speech == {"audio": AUDIO, "request_id": REQUEST_ID}
    assert [(request.method, request.url) for request in elevenlabs_api.requests] == [
        ("GET", httpx.URL(f"{API}/v2/voices", params={"voice_type": "personal", **PAGE})),
        ("GET", httpx.URL(f"{API}/v1/models")),
        ("POST", httpx.URL(SPEECH, params={"output_format": FORMAT})),
    ]
    assert {request.headers["xi-api-key"] for request in elevenlabs_api.requests} == {KEY}
    assert json.loads(elevenlabs_api.requests[2].content) == {
        **options,
        "text": TEXT,
        "model_id": MODEL_ID,
    }


async def test_speech_streams_as_audio_arrives(client, elevenlabs_api):
    received = []

    async def audio():
        yield AUDIO[:4]
        assert received == [AUDIO[:4]]
        yield AUDIO[4:]

    response = httpx.Response(200, content=audio(), headers={"request-id": REQUEST_ID})
    elevenlabs_api.answers = [response]
    options = {"voice_settings": {"stability": 0.5}}

    async with client.stream_speech(
        VOICE_ID, TEXT, options, model_id=MODEL_ID, output_format=FORMAT
    ) as (request_id, chunks):
        assert request_id == REQUEST_ID
        async for chunk in chunks:
            received.append(chunk)

    assert response.is_closed
    assert b"".join(received) == AUDIO
    [request] = elevenlabs_api.requests
    assert request.method == "POST"
    assert request.url == httpx.URL(f"{SPEECH}/stream", params={"output_format": FORMAT})
    assert request.headers["xi-api-key"] == KEY
    assert json.loads(request.content) == {**options, "text": TEXT, "model_id": MODEL_ID}


@pytest.mark.parametrize("failure", [httpx.ReadError, asyncio.CancelledError])
async def test_interrupted_speech_closes_without_another_request(client, elevenlabs_api, failure):
    async def audio():
        yield AUDIO[:4]
        raise failure("interrupted")

    response = httpx.Response(200, content=audio())
    elevenlabs_api.answers = [response]

    with pytest.raises(failure, match="interrupted"):
        async with client.stream_speech(
            VOICE_ID, TEXT, model_id=MODEL_ID, output_format=FORMAT
        ) as (request_id, chunks):
            assert request_id == ""
            assert await anext(chunks) == AUDIO[:4]
            await anext(chunks)

    assert response.is_closed
    assert len(elevenlabs_api.requests) == 1


async def test_a_refused_stream_omits_the_submitted_text(elevenlabs, client, elevenlabs_api):
    async def errors():
        yield json.dumps(VALIDATION_ERROR).encode()

    response = httpx.Response(422, content=errors(), headers={"request-id": REQUEST_ID})
    elevenlabs_api.answers = [response]

    with pytest.raises(elevenlabs.ElevenlabsError, match="body.text: string_too_long") as raised:
        async with client.stream_speech(VOICE_ID, TEXT, model_id=MODEL_ID, output_format=FORMAT):
            pytest.fail("A refused request must not yield audio")

    assert response.is_closed
    assert raised.value.request_id == REQUEST_ID
    assert TEXT not in str(raised.value)
    assert len(elevenlabs_api.requests) == 1


async def test_a_voice_list_follows_next_page_token_while_has_more(client, elevenlabs_api):
    elevenlabs_api.answers = [
        listed(GEORGE, next_page_token="eyJvZmZzZXQiOjEwMH0"),
        listed(NARRATOR),
    ]

    assert await client.list_voices() == [GEORGE, NARRATOR]

    assert [request.url for request in elevenlabs_api.requests] == [
        httpx.URL(f"{API}/v2/voices", params=PAGE),
        httpx.URL(f"{API}/v2/voices", params={**PAGE, "next_page_token": "eyJvZmZzZXQiOjEwMH0"}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason", "code", "request_id"),
    [
        (
            refused(404, VOICE_NOT_FOUND),
            "voice_not_found: The specified voice ID does not exist.",
            "voice_not_found",
            REQUEST_ID,
        ),
        (
            refused(401, QUOTA_EXCEEDED),
            "quota_exceeded: You have insufficient quota to complete the request.",
            "quota_exceeded",
            "",
        ),
        (
            httpx.Response(422, json=VALIDATION_ERROR, headers={"request-id": REQUEST_ID}),
            "query.output_format: enum, body.text: string_too_long",
            "",
            REQUEST_ID,
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "Bad Gateway", "", ""),
    ],
    ids=[
        "unavailable voice",
        "spent credits with the code in status",
        "unsupported format",
        "answer with no json",
    ],
)
async def test_a_refused_speech_raises_the_status_and_the_code_of_elevenlabs(
    elevenlabs, client, elevenlabs_api, answer, reason, code, request_id
):
    elevenlabs_api.answers = [answer]

    with pytest.raises(elevenlabs.ElevenlabsError) as raised:
        await client.create_speech(VOICE_ID, TEXT, model_id=MODEL_ID, output_format=FORMAT)

    assert str(raised.value) == (
        f"ElevenLabs answered POST {SPEECH} with HTTP {answer.status_code}: {reason}"
    )
    assert (raised.value.status_code, raised.value.code, raised.value.request_id) == (
        answer.status_code,
        code,
        request_id,
    )


def test_a_step_of_an_app_file_takes_the_api_key_of_elevenlabs(elevenlabs, tmp_path):
    app_file = tmp_path / "narration.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
