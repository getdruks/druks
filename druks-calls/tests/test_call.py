import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from calls.call import Call, get_model
from fastapi import WebSocket
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.pipeline.worker import PipelineWorker
from pipecat.services.mcp_service import MCPClient
from pipecat.workers.runner import WorkerRunner


def test_the_oldest_pickup_answer_can_run_a_call(monkeypatch):
    # Never change this answer: Druks installations on the oldest supported release send it.
    pickup = {
        "prompt": "Help with tickets.",
        "facts": {
            "caller": "+15550000001",
            "number": "+15550000002",
            "local_time": "2026-12-07T12:00:00+00:00",
            "earlier_lines": [
                {
                    "role": "user",
                    "text": "Is my ticket open?",
                    "said_at": "2026-12-06T12:00:00+00:00",
                }
            ],
            "run_outcomes": ["Ticket 12 is closed."],
        },
        "mcp": {
            "url": "http://druks.test/mcp",
            "bearer": "a-bearer",
            "conversation": "a-conversation",
        },
        "voice": {
            "model": "openai/gpt-realtime-mini",
            "api_key": "a-key",
            "transcription_model": "gpt-4o-mini-transcribe",
        },
        "limits": {"max_call_seconds": 300, "no_speech_seconds": 15},
    }
    events = []

    def receive_event(request):
        events.append(json.loads(request.content))
        return httpx.Response(200)

    mcp = AsyncMock()
    mcp.tools.return_value = ToolsSchema(standard_tools=[])
    sleep = asyncio.sleep
    call_timer = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", call_timer)
    monkeypatch.setattr(MCPClient, "__aenter__", AsyncMock(return_value=mcp))
    monkeypatch.setattr(MCPClient, "__aexit__", AsyncMock(return_value=False))
    monkeypatch.setattr(WorkerRunner, "add_workers", AsyncMock())
    monkeypatch.setattr(PipelineWorker, "stop_when_done", AsyncMock())
    monkeypatch.setattr(
        "calls.call.parse_telephony_websocket",
        AsyncMock(return_value=("twilio", {"stream_id": "a-stream"})),
    )

    async def run_call():
        async with httpx.AsyncClient(
            base_url="http://druks.test", transport=httpx.MockTransport(receive_event)
        ) as druks:
            call = Call(druks=druks, token="a-token")

            async def run():
                call.add_line(sequence=1, role="user", text="Hello.")
                await sleep(0)

            monkeypatch.setattr(WorkerRunner, "run", AsyncMock(side_effect=run))
            websocket = WebSocket(
                scope={"type": "websocket"}, receive=AsyncMock(), send=AsyncMock()
            )
            await call.run(websocket=websocket, pickup=pickup)

    asyncio.run(run_call())

    call_timer.assert_awaited_once_with(300)
    assert events == [
        {"action": "line", "token": "a-token", "sequence": 1, "role": "user", "text": "Hello."},
        {"action": "ended", "token": "a-token"},
    ]


@pytest.mark.parametrize(
    "card, openai_voice, google_voice",
    [({}, None, "Charon"), ({"voice_name": "marin"}, "marin", "marin")],
)
def test_the_voice_name_picks_the_voice(card, openai_voice, google_voice):
    voice = {"api_key": "a-key", "transcription_model": "gpt-4o-mini-transcribe", **card}
    pickup = {"prompt": "Help with tickets.", "facts": {}, "limits": {"no_speech_seconds": 15}}
    tools = ToolsSchema(standard_tools=[])

    openai, _, _ = get_model(
        pickup={**pickup, "voice": {**voice, "model": "openai/gpt-realtime-mini"}}, tools=tools
    )
    google, _, _ = get_model(
        pickup={**pickup, "voice": {**voice, "model": "google/gemini-2.5-flash-native-audio"}},
        tools=tools,
    )

    assert openai.settings.session_properties.audio.output.voice == openai_voice
    assert google.settings.voice == google_voice
