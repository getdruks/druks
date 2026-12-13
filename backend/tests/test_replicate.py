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

API = "https://api.replicate.com/v1"
TOKEN = "r8_secret-replicate-token"
MODEL = "black-forest-labs/flux-schnell"
PREDICTION = {
    "id": "gm3qorzdhgbfurvjtvhg6dckhu",
    "model": MODEL,
    "input": {"prompt": "A lighthouse at dawn"},
    "status": "starting",
    "output": None,
    "error": None,
    "urls": {
        "get": f"{API}/predictions/gm3qorzdhgbfurvjtvhg6dckhu",
        "cancel": f"{API}/predictions/gm3qorzdhgbfurvjtvhg6dckhu/cancel",
        "web": "https://replicate.com/p/gm3qorzdhgbfurvjtvhg6dckhu",
    },
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: images
workflows:
  - name: draw
    runs: {onDemand: true}
    steps:
      - name: start
        run: |
          curl -s -X POST https://api.replicate.com/v1/predictions \\
            -H "Authorization: Bearer $REPLICATE_API_KEY" \\
            -H "Content-Type: application/json" \\
            -d '{"version": "black-forest-labs/flux-schnell", "input": {"prompt": "A ship"}}'
        secrets: [replicate.api_key]
"""


@pytest.fixture
def replicate(declared_services):
    # No app of the suite uses Replicate, so only the tests that need it declare it.
    module = import_module("druks.services.replicate")
    service_registry.register(module.Replicate)
    return module


@pytest.fixture
def replicate_api(monkeypatch):
    """Replicate: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(replicate, monkeypatch):
    card = SimpleNamespace(identity={"username": "acme"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(replicate.Replicate, "get", AsyncMock(return_value=card))
    return await replicate.Replicate.get_client()


async def test_the_card_names_the_account_of_the_token(replicate, replicate_api):
    account = {"type": "organization", "username": "acme", "name": "Acme Corp, Inc."}
    replicate_api.answers = [httpx.Response(200, json=account)]
    settings = replicate.Replicate.settings_model(api_key=TOKEN)

    assert await replicate.Replicate.verify(settings) == {
        "username": "acme",
        "account_type": "organization",
    }

    [request] = replicate_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/account"))
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_card_refuses_a_token_that_replicate_does_not_accept(replicate, replicate_api):
    unauthenticated = {"detail": "You did not pass a valid authentication token"}
    replicate_api.answers = [httpx.Response(401, json=unauthenticated)]

    with pytest.raises(ServiceConnectError) as raised:
        await replicate.Replicate.verify(replicate.Replicate.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Replicate answered GET {API}/account with HTTP 401: You did not pass a valid "
        "authentication token"
    )


async def test_the_card_refuses_a_token_when_replicate_gives_no_answer(
    replicate, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await replicate.Replicate.verify(replicate.Replicate.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Replicate. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_replicate_its_json_with_the_token(client, replicate_api):
    model_input = {"prompt": "A lighthouse at dawn", "num_outputs": 1}
    succeeded = {
        **PREDICTION,
        "status": "succeeded",
        "output": ["https://replicate.delivery/xezq/lighthouse.webp"],
    }
    canceled = {**PREDICTION, "status": "canceled"}
    replicate_api.answers = [
        httpx.Response(201, json=PREDICTION),
        httpx.Response(200, json=succeeded),
        httpx.Response(200, json=canceled),
    ]

    assert await client.create_prediction(MODEL, model_input) == PREDICTION
    assert await client.get_prediction(PREDICTION["id"]) == succeeded
    assert await client.cancel_prediction(PREDICTION["id"]) == canceled

    assert [(request.method, request.url) for request in replicate_api.requests] == [
        ("POST", httpx.URL(f"{API}/predictions")),
        ("GET", httpx.URL(f"{API}/predictions/gm3qorzdhgbfurvjtvhg6dckhu")),
        ("POST", httpx.URL(f"{API}/predictions/gm3qorzdhgbfurvjtvhg6dckhu/cancel")),
    ]
    assert {request.headers["Authorization"] for request in replicate_api.requests} == {
        f"Bearer {TOKEN}"
    }
    created = replicate_api.requests[0]
    assert json.loads(created.content) == {"version": MODEL, "input": model_input}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                429, json={"detail": "Request was throttled. Expected available in 1 second."}
            ),
            "HTTP 429: Request was throttled. Expected available in 1 second.",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["rate limit", "answer with no json"],
)
async def test_a_refused_call_raises_the_detail_of_replicate(
    replicate, client, replicate_api, answer, reason
):
    replicate_api.answers = [answer]

    with pytest.raises(replicate.ReplicateError) as raised:
        await client.create_prediction(MODEL, {"prompt": "A lighthouse at dawn"})

    assert str(raised.value) == f"Replicate answered POST {API}/predictions with {reason}"


def test_a_step_of_an_app_file_takes_the_token_of_replicate(replicate, tmp_path):
    app_file = tmp_path / "images.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
