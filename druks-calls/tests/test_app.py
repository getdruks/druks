from contextlib import ExitStack
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import AsyncMock

import httpx
import httpx2
import pytest
from calls.app import app
from calls.call import Call, get_model
from fastapi.testclient import TestClient
from opentelemetry import trace
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from starlette.websockets import WebSocketDisconnect


def test_a_pickup_that_druks_refuses_refuses_the_stream(monkeypatch):
    monkeypatch.setenv("DRUKS_URL", "http://druks.test")
    post = AsyncMock(return_value=httpx.Response(401))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    headers = {"X-Twilio-Signature": "signed"}

    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect) as refusal,
        client.websocket_connect("/_calls/a-token", headers=headers),
    ):
        pass

    assert refusal.value.code == 1008
    pickup = {"action": "pickup", "token": "a-token", "signature": "signed"}
    assert post.await_args.kwargs["json"] == pickup


@pytest.mark.parametrize("druks_url", ["http://druks.test", ""])
def test_each_stream_picks_up_its_call_at_its_druks(monkeypatch, druks_url):
    monkeypatch.setenv("DRUKS_URL", druks_url)
    urls = []

    def pick_up(request):
        urls.append(str(request.url))
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(pick_up))
    )
    monkeypatch.setattr(Call, "run", AsyncMock())

    with TestClient(app) as client:
        for name in ("first", "second"):
            headers = {"X-Druks-Url": f"http://{name}.test"}
            with client.websocket_connect(f"/_calls/{name}", headers=headers):
                pass

    assert urls == [
        f"{druks_url or 'http://first.test'}/_external/calls/events/",
        f"{druks_url or 'http://second.test'}/_external/calls/events/",
    ]


def test_a_stream_without_a_druks_address_is_refused(monkeypatch):
    monkeypatch.delenv("DRUKS_URL", raising=False)
    post = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect) as refusal,
        client.websocket_connect("/_calls/a-token"),
    ):
        pass

    assert refusal.value.code == 1008
    post.assert_not_awaited()


def test_the_live_call_limit_is_shared_by_all_druks(monkeypatch):
    monkeypatch.delenv("DRUKS_URL", raising=False)
    post = AsyncMock(return_value=httpx.Response(200, json={}))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    async def run(call, *, websocket, pickup):
        await websocket.receive()

    monkeypatch.setattr(Call, "run", run)

    with TestClient(app) as client, ExitStack() as streams:
        for number in range(10):
            streams.enter_context(
                client.websocket_connect(
                    f"/_calls/{number}", headers={"X-Druks-Url": f"http://druks-{number}.test"}
                )
            )
        with (
            pytest.raises(WebSocketDisconnect) as refusal,
            client.websocket_connect(
                "/_calls/eleventh", headers={"X-Druks-Url": "http://eleventh.test"}
            ),
        ):
            pass

        assert refusal.value.code == 1013
        assert post.await_count == 10


@pytest.mark.parametrize(
    "model, service",
    [
        ("openai/gpt-realtime-mini", OpenAIRealtimeLLMService),
        ("google/gemini-2.5-flash-native-audio", GeminiLiveLLMService),
    ],
)
def test_the_models_vendor_picks_its_service(model, service):
    pickup = {
        "voice": {
            "model": model,
            "api_key": "key",
            "voice_name": "",
            "transcription_model": "gpt-4o-mini-transcribe",
        },
        "prompt": "Help with tickets.",
        "facts": {},
        "limits": {"no_speech_seconds": 15},
    }

    model_service, _, _ = get_model(pickup=pickup, tools=ToolsSchema(standard_tools=[]))

    assert isinstance(model_service, service)


def test_a_call_and_its_requests_to_druks_are_one_trace(monkeypatch, collector):
    traces = []

    class Druks(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            traces.append(self.headers["traceparent"].split("-")[1])
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    # The tracing follows only a request that goes out on a real connection.
    druks = HTTPServer(("127.0.0.1", 0), Druks)
    Thread(target=druks.serve_forever, daemon=True).start()
    monkeypatch.setenv("DRUKS_URL", f"http://127.0.0.1:{druks.server_port}")

    async def hang_up(call, *, websocket, pickup):
        # The MCP client sends the tools of a call on httpx2.
        async with httpx2.AsyncClient(base_url=str(call.druks.base_url)) as mcp:
            await mcp.post("/mcp")
        await call.post("ended")
        await websocket.close()

    monkeypatch.setattr(Call, "run", hang_up)

    with (
        TestClient(app) as client,
        client.websocket_connect("/_calls/a-token") as stream,
        pytest.raises(WebSocketDisconnect),
    ):
        stream.receive_text()
    druks.shutdown()

    trace.get_tracer_provider().force_flush()
    spans = collector.get_finished_spans()
    (call,) = [span for span in spans if span.name == "call"]
    assert traces == [format(call.context.trace_id, "032x")] * 3
    # Druks continues the trace under these spans, so each one must reach the collector.
    requests = [span for span in spans if span.name == "POST"]
    assert [span.parent.span_id for span in requests] == [call.context.span_id] * 3
