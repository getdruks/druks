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

QUEUE = "https://queue.fal.run"
PLATFORM = "https://api.fal.ai"
KEY = "secret-fal-key"
MODEL = "fal-ai/flux/dev"
REQUEST_ID = "764cabcf-b745-4b3e-ae38-1200304cf45b"
# fal keeps a request under the owner and the app of its model, without the endpoint path.
REQUEST = f"{QUEUE}/fal-ai/flux/requests/{REQUEST_ID}"
# The URLs of the answer name another host, so a client that follows them sends the key there.
ELSEWHERE = f"https://elsewhere.example/fal-ai/flux/requests/{REQUEST_ID}"
QUEUED = {
    "status": "IN_QUEUE",
    "request_id": REQUEST_ID,
    "response_url": ELSEWHERE,
    "status_url": f"{ELSEWHERE}/status",
    "cancel_url": f"{ELSEWHERE}/cancel",
    "queue_position": 0,
}
REFUSED_INPUT = {
    "detail": [
        {
            "loc": ["body", "image_url"],
            "msg": "Failed to fetch https://media.example/?signature=private",
            "input": {
                "prompt": "private prompt",
                "image_url": "https://media.example/?signature=private",
            },
            "type": "file_download_error",
        },
    ],
    "request_id": REQUEST_ID,
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: posters
workflows:
  - name: draw
    runs: {onDemand: true}
    steps:
      - name: submit
        run: |
          curl -s -X POST https://queue.fal.run/fal-ai/flux/schnell \\
            -H "Authorization: $FAL_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"prompt": "A ship"}'
        secrets: [fal.api_key]
"""


@pytest.fixture
def fal(declared_services):
    # No app of the suite uses fal, so only the tests that need it declare it.
    module = import_module("druks.services.fal")
    service_registry.register(module.Fal)
    return module


@pytest.fixture
def fal_api(monkeypatch):
    """fal: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(fal, monkeypatch):
    card = SimpleNamespace(identity={}, secrets={"api_key": KEY})
    monkeypatch.setattr(fal.Fal, "get", AsyncMock(return_value=card))
    return await fal.Fal.get_client()


async def test_the_card_checks_the_key_with_the_price_of_a_model(fal, fal_api):
    price = {
        "endpoint_id": "fal-ai/flux/dev",
        "unit_price": 0.025,
        "unit": "image",
        "currency": "USD",
    }
    pricing = {"prices": [price], "next_cursor": None, "has_more": False}
    fal_api.answers = [httpx.Response(200, json=pricing)]

    assert await fal.Fal.verify(fal.Fal.settings_model(api_key=KEY)) == {}

    [request] = fal_api.requests
    assert (request.method, request.url) == (
        "GET",
        httpx.URL(f"{PLATFORM}/v1/models/pricing", params={"endpoint_id": "fal-ai/flux/dev"}),
    )
    assert request.headers["Authorization"] == f"Key {KEY}"


async def test_the_card_refuses_a_key_that_fal_does_not_accept(fal, fal_api):
    unauthorized = {"error": {"type": "authorization_error", "message": "Authentication required"}}
    fal_api.answers = [httpx.Response(401, json=unauthorized)]

    with pytest.raises(ServiceConnectError) as raised:
        await fal.Fal.verify(fal.Fal.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"fal answered GET {PLATFORM}/v1/models/pricing with HTTP 401: authorization_error"
    )


async def test_the_card_refuses_a_key_when_fal_gives_no_answer(fal, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Key {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await fal.Fal.verify(fal.Fal.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach fal. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_fal_its_json_with_the_key(client, fal_api):
    model_input = {"prompt": "A lighthouse at dawn", "image_url": "https://example.com/sketch.png"}
    completed = {
        "status": "COMPLETED",
        "request_id": REQUEST_ID,
        "logs": [{"message": "Generating the image", "timestamp": "2026-12-14T09:00:02Z"}],
        "metrics": {"inference_time": 3.42},
    }
    output = {"images": [{"url": "https://v3.fal.media/files/rabbit/abc123.png"}], "seed": 42}
    fal_api.answers = [
        httpx.Response(200, json=QUEUED),
        httpx.Response(202, json=QUEUED),
        httpx.Response(200, json=completed),
        httpx.Response(200, json=output),
        httpx.Response(202, json={"status": "CANCELLATION_REQUESTED"}),
    ]

    assert await client.submit_request(MODEL, model_input) == QUEUED
    assert await client.get_request_status(MODEL, REQUEST_ID) == QUEUED
    assert await client.get_request_status(MODEL, REQUEST_ID, logs=True) == completed
    assert await client.get_request_result(MODEL, REQUEST_ID) == output
    assert await client.cancel_request(MODEL, REQUEST_ID) == {"status": "CANCELLATION_REQUESTED"}

    assert [(request.method, request.url) for request in fal_api.requests] == [
        ("POST", httpx.URL(f"{QUEUE}/fal-ai/flux/dev")),
        ("GET", httpx.URL(f"{REQUEST}/status", params={"logs": 0})),
        ("GET", httpx.URL(f"{REQUEST}/status", params={"logs": 1})),
        ("GET", httpx.URL(REQUEST)),
        ("PUT", httpx.URL(f"{REQUEST}/cancel")),
    ]
    assert {request.headers["Authorization"] for request in fal_api.requests} == {f"Key {KEY}"}
    assert json.loads(fal_api.requests[0].content) == model_input


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(422, json=REFUSED_INPUT),
            f"HTTP 422: body.image_url: file_download_error (request {REQUEST_ID})",
        ),
        (httpx.Response(400, json={"status": "ALREADY_COMPLETED"}), "HTTP 400: ALREADY_COMPLETED"),
        (httpx.Response(400, json={"detail": "private prompt"}), "HTTP 400: Bad Request"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["invalid input", "status", "unknown error", "answer with no json"],
)
async def test_a_refused_call_reports_the_error_without_the_input(
    fal, client, fal_api, answer, reason
):
    fal_api.answers = [answer]

    with pytest.raises(fal.FalError) as raised:
        await client.get_request_result(MODEL, REQUEST_ID)

    assert str(raised.value) == f"fal answered GET {REQUEST} with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_fal(fal, tmp_path):
    app_file = tmp_path / "posters.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
