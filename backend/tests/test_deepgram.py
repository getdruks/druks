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

API = "https://api.deepgram.com"
KEY = "secret-deepgram-key"
LISTEN = f"{API}/v1/listen"
RECORDING_URL = "https://dpgr.am/spacewalk.wav"
REQUEST_ID = "2479c8c8-8185-40ac-9ac6-f0874419f793"
NO_CREDITS = (
    "Project does not have enough credits for an ASR request and does not have an overage "
    "agreement."
)
TRANSCRIPTION = {
    "metadata": {"request_id": REQUEST_ID, "duration": 25.933313, "channels": 1},
    "results": {
        "channels": [
            {
                "alternatives": [
                    {
                        "transcript": "Yeah. As much as it's worth celebrating.",
                        "confidence": 0.99902344,
                        "words": [
                            {
                                "word": "yeah",
                                "start": 0.08,
                                "end": 0.32,
                                "confidence": 0.9975586,
                                "speaker": 0,
                                "speaker_confidence": 0.5853265,
                                "punctuated_word": "Yeah.",
                            },
                        ],
                    },
                ],
            },
        ],
    },
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: call_notes
workflows:
  - name: transcribe
    runs: {onDemand: true}
    steps:
      - name: transcribe
        run: |
          curl -s -X POST "https://api.deepgram.com/v1/listen?model=nova-3&punctuate=true" \\
            -H "Authorization: Token $DEEPGRAM_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"url": "https://dpgr.am/spacewalk.wav"}'
        secrets: [deepgram.api_key]
"""


def refused(status: int, code: str, message: str) -> httpx.Response:
    """Deepgram's error JSON."""
    return httpx.Response(
        status, json={"err_code": code, "err_msg": message, "request_id": REQUEST_ID}
    )


@pytest.fixture
def deepgram(declared_services):
    # No app of the suite uses Deepgram, so only the tests that need it declare it.
    module = import_module("druks.services.deepgram")
    service_registry.register(module.Deepgram)
    return module


@pytest.fixture
def deepgram_api(monkeypatch):
    """Deepgram: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(deepgram, monkeypatch):
    card = SimpleNamespace(identity={"projects": "Transcripts"}, secrets={"api_key": KEY})
    monkeypatch.setattr(deepgram.Deepgram, "get", AsyncMock(return_value=card))
    return await deepgram.Deepgram.get_client()


async def test_the_card_names_the_projects_of_the_api_key(deepgram, deepgram_api):
    projects = [
        {"project_id": "3f2b7a40-5c1e-4c3a-9f0e-6d1c2b3a4f5e", "name": "Transcripts"},
        {"project_id": "8a9b0c1d-2e3f-4a5b-8c7d-9e0f1a2b3c4d", "name": "Calls"},
    ]
    deepgram_api.answers = [httpx.Response(200, json={"projects": projects})]

    assert await deepgram.Deepgram.verify(deepgram.Deepgram.settings_model(api_key=KEY)) == {
        "projects": "Transcripts, Calls"
    }

    [request] = deepgram_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/v1/projects"))
    assert request.headers["Authorization"] == f"Token {KEY}"


async def test_the_card_refuses_a_key_that_deepgram_does_not_accept(deepgram, deepgram_api):
    deepgram_api.answers = [refused(401, "INVALID_AUTH", "Invalid credentials.")]

    with pytest.raises(ServiceConnectError) as raised:
        await deepgram.Deepgram.verify(deepgram.Deepgram.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Deepgram answered GET {API}/v1/projects with HTTP 401: INVALID_AUTH: Invalid "
        f"credentials. (request ID {REQUEST_ID})"
    )


async def test_the_card_refuses_a_key_when_deepgram_gives_no_answer(deepgram, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Token {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await deepgram.Deepgram.verify(deepgram.Deepgram.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Deepgram. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_deepgram_the_recording_with_the_api_key(client, deepgram_api):
    options = {"model": "nova-3", "language": "en", "punctuate": True, "diarize_model": "latest"}
    recording = b"RIFF$\x00\x00\x00WAVEfmt "
    deepgram_api.answers = [
        httpx.Response(200, json=TRANSCRIPTION),
        httpx.Response(200, json=TRANSCRIPTION),
    ]

    assert await client.transcribe_url(RECORDING_URL, options) == TRANSCRIPTION
    assert await client.transcribe_file(recording) == TRANSCRIPTION

    assert [(request.method, request.url) for request in deepgram_api.requests] == [
        ("POST", httpx.URL(LISTEN, params=options)),
        ("POST", httpx.URL(LISTEN)),
    ]
    assert {request.headers["Authorization"] for request in deepgram_api.requests} == {
        f"Token {KEY}"
    }
    by_url, by_file = deepgram_api.requests
    assert (by_url.headers["Content-Type"], json.loads(by_url.content)) == (
        "application/json",
        {"url": RECORDING_URL},
    )
    assert (by_file.headers["Content-Type"], by_file.content) == (
        "application/octet-stream",
        recording,
    )


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(402, "ASR_PAYMENT_REQUIRED", NO_CREDITS),
            f"HTTP 402: ASR_PAYMENT_REQUIRED: {NO_CREDITS} (request ID {REQUEST_ID})",
        ),
        (
            httpx.Response(
                400,
                json={
                    "category": "INVALID_JSON",
                    "message": "Invalid JSON submitted.",
                    "details": "Json deserialize error: expected `:` at line 3 column 13",
                    "request_id": REQUEST_ID,
                },
            ),
            "HTTP 400: INVALID_JSON: Invalid JSON submitted. Json deserialize error: expected "
            f"`:` at line 3 column 13 (request ID {REQUEST_ID})",
        ),
        (httpx.Response(504, text="<html>Gateway Timeout</html>"), "HTTP 504: Gateway Timeout"),
    ],
    ids=["no credits", "newer error", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_deepgram(
    deepgram, client, deepgram_api, answer, reason
):
    deepgram_api.answers = [answer]

    with pytest.raises(deepgram.DeepgramError) as raised:
        await client.transcribe_url(RECORDING_URL)

    assert str(raised.value) == f"Deepgram answered POST {LISTEN} with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_deepgram(deepgram, tmp_path):
    app_file = tmp_path / "call_notes.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
