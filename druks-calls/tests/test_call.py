import asyncio
import itertools
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import websockets
from calls.call import Call, get_model
from fastapi import WebSocket
from opentelemetry import trace
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.frames import frames
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor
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


def test_an_openai_call_loads_no_local_turn_model(monkeypatch):
    load_turn_model = Mock(return_value=None)
    monkeypatch.setattr(LocalSmartTurnAnalyzerV3, "__init__", load_turn_model)
    pickup = {
        "prompt": "Help with tickets.",
        "facts": {},
        "voice": {
            "model": "openai/gpt-realtime-mini",
            "api_key": "a-key",
            "transcription_model": "gpt-4o-mini-transcribe",
        },
        "limits": {"no_speech_seconds": 15},
    }

    _, caller_settings, _ = get_model(pickup=pickup, tools=ToolsSchema(standard_tools=[]))
    LLMContextAggregatorPair(context=LLMContext(), user_params=caller_settings)

    load_turn_model.assert_not_called()


class Model(FrameProcessor):
    """A voice model that greets the caller, and ends the call at the first sound it hears."""

    def __init__(self, call):
        super().__init__()
        self.call = call
        self.heard = []

    async def say(self, text):
        await self.push_frame(frames.LLMFullResponseStartFrame())
        await self.push_frame(frames.LLMTextFrame(text))
        await self.push_frame(frames.LLMFullResponseEndFrame())

    async def answer_tool(self, result):
        # The model answers a tool in a turn of its own, after the tool.
        asyncio.get_running_loop().call_later(
            0.05, lambda: asyncio.ensure_future(self.say("Goodbye."))
        )

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, frames.LLMContextFrame):
            await self.say("Hello.")
        elif isinstance(frame, frames.InputAudioRawFrame):
            self.heard.append(frame.audio)
            await self.call.end_call(SimpleNamespace(result_callback=self.answer_tool, llm=self))
        else:
            await self.push_frame(frame, direction)


class Phone(FrameProcessor):
    """Both ends of the phone line."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def call_with_a_greeting(monkeypatch):
    """Run a call in which the model greets, a sound comes on the line during the greeting,
    and the caller then speaks. Return what the model heard and what Druks got."""
    pickup = {
        "prompt": "Help with tickets.",
        "facts": {},
        "mcp": {"url": "http://druks.test/mcp", "bearer": "a-bearer", "conversation": "a-call"},
        "voice": {
            "model": "openai/gpt-realtime-mini",
            "api_key": "a-key",
            "transcription_model": "gpt-4o-mini-transcribe",
        },
        "limits": {"max_call_seconds": 60, "no_speech_seconds": 60},
    }
    events = []

    def receive_event(request):
        events.append(json.loads(request.content))
        return httpx.Response(200)

    mcp = AsyncMock()
    mcp.tools.return_value = ToolsSchema(standard_tools=[])
    monkeypatch.setattr(MCPClient, "__aenter__", AsyncMock(return_value=mcp))
    monkeypatch.setattr(MCPClient, "__aexit__", AsyncMock(return_value=False))
    monkeypatch.setattr(
        "calls.call.parse_telephony_websocket",
        AsyncMock(return_value=("twilio", {"stream_id": "a-stream"})),
    )

    async def run_call():
        async with httpx.AsyncClient(
            base_url="http://druks.test", transport=httpx.MockTransport(receive_event)
        ) as druks:
            call = Call(druks=druks, token="a-token")
            model, caller, speaker, handlers = Model(call), Phone(), Phone(), {}
            transport = SimpleNamespace(
                input=lambda: caller,
                output=lambda: speaker,
                event_handler=lambda name: partial(handlers.__setitem__, name),
            )
            _, *caller_settings = get_model(pickup=pickup, tools=ToolsSchema(standard_tools=[]))
            monkeypatch.setattr("calls.call.FastAPIWebsocketTransport", lambda **_: transport)
            monkeypatch.setattr("calls.call.get_model", lambda **_: (model, *caller_settings))

            async def make_sound(audio):
                await caller.push_frame(
                    frames.InputAudioRawFrame(audio=audio, sample_rate=24000, num_channels=1)
                )
                await asyncio.sleep(0.05)

            running = asyncio.create_task(call.run(websocket=None, pickup=pickup))
            await asyncio.sleep(0.2)
            await handlers["on_client_connected"](transport, None)
            await speaker.broadcast_frame(frames.BotStartedSpeakingFrame)
            await asyncio.sleep(0.05)
            await make_sound(b"echo")
            await speaker.broadcast_frame(frames.BotStoppedSpeakingFrame)
            await asyncio.sleep(0.05)
            await make_sound(b"bye.")
            await asyncio.wait_for(running, timeout=5)
            return model.heard

    return asyncio.run(run_call()), events


def test_the_greeting_is_not_cut_off_and_the_call_ends_after_the_goodbye(monkeypatch):
    heard, events = call_with_a_greeting(monkeypatch)

    assert heard == [b"bye."]
    lines = [event["text"] for event in events if event["action"] == "line"]
    assert lines == ["Hello.", "Goodbye."]


def test_the_spans_of_a_conversation_are_in_the_trace_of_its_call(monkeypatch, collector):
    with trace.get_tracer("calls").start_as_current_span("call") as call:
        call_with_a_greeting(monkeypatch)

    trace.get_tracer_provider().force_flush()
    spans = {span.name: span for span in collector.get_finished_spans()}
    assert spans["conversation"].attributes["conversation.id"] == "a-call"
    assert call.attributes["conversation.id"] == "a-call"
    assert spans["turn"].parent.span_id == spans["conversation"].context.span_id
    assert spans["conversation"].parent.span_id == call.get_span_context().span_id


def run_openai_call(monkeypatch, *, answer, hang_up_after=None):
    """Run a call on OpenAI's model until it ends. `answer` gets each event that the call
    sends, and a function that sends an event back. The caller hangs up when
    `hang_up_after` is set. Return the actions that the call posted to Druks."""
    pickup = {
        "prompt": "Help with tickets.",
        "facts": {},
        "mcp": {"url": "http://druks.test/mcp", "bearer": "a-bearer", "conversation": "a-call"},
        "voice": {
            "model": "openai/gpt-realtime-mini",
            "api_key": "a-key",
            "transcription_model": "gpt-4o-mini-transcribe",
        },
        "limits": {"max_call_seconds": 60, "no_speech_seconds": 60},
    }
    actions = []

    def receive_event(request):
        actions.append(json.loads(request.content)["action"])
        return httpx.Response(200)

    mcp = AsyncMock()
    mcp.tools.return_value = ToolsSchema(standard_tools=[])
    monkeypatch.setattr(MCPClient, "__aenter__", AsyncMock(return_value=mcp))
    monkeypatch.setattr(MCPClient, "__aexit__", AsyncMock(return_value=False))
    monkeypatch.setattr(
        "calls.call.parse_telephony_websocket",
        AsyncMock(return_value=("twilio", {"stream_id": "a-stream"})),
    )

    async def run_call():
        async def answer_as_openai(stream):
            event_ids = itertools.count()

            async def send(**event):
                await stream.send(json.dumps({"event_id": str(next(event_ids)), **event}))

            await send(type="session.created", session={})
            async for message in stream:
                sent = json.loads(message)["type"]
                if sent == "session.update":
                    await send(type="session.updated", session={})
                else:
                    await answer(sent, send)

        def get_model_at(url, **arguments):
            model, *caller_settings = get_model(**arguments)
            model.base_url = url
            return model, *caller_settings

        async with (
            websockets.serve(answer_as_openai, "127.0.0.1", 0) as openai,
            httpx.AsyncClient(
                base_url="http://druks.test", transport=httpx.MockTransport(receive_event)
            ) as druks,
        ):
            url = f"ws://127.0.0.1:{openai.sockets[0].getsockname()[1]}"
            handlers = {}
            transport = SimpleNamespace(
                input=Phone,
                output=Phone,
                event_handler=lambda name: partial(handlers.__setitem__, name),
            )
            monkeypatch.setattr("calls.call.FastAPIWebsocketTransport", lambda **_: transport)
            monkeypatch.setattr("calls.call.get_model", partial(get_model_at, url))
            running = asyncio.create_task(
                Call(druks=druks, token="a-token").run(websocket=None, pickup=pickup)
            )
            await asyncio.sleep(0.2)
            await handlers["on_client_connected"](transport, None)
            if hang_up_after:
                await asyncio.wait_for(hang_up_after.wait(), timeout=5)
                await asyncio.sleep(0.05)
                assert not running.done(), "The call ended before the caller hung up."
                await handlers["on_client_disconnected"](transport, None)
            # wait_for would cancel a call that goes on, and the call would then end.
            ended, _ = await asyncio.wait([running], timeout=5)
            running.cancel()
            assert ended, "The call did not end."
            running.result()

    asyncio.run(run_call())
    return actions


def test_the_greeting_of_an_openai_call_has_the_time_to_its_first_sound(monkeypatch, collector):
    greeted = asyncio.Event()

    async def greet(sent, send):
        if sent == "response.create":
            await asyncio.sleep(0.2)
            await send(
                type="response.output_audio.delta",
                response_id="a-reply",
                item_id="an-item",
                output_index=0,
                content_index=0,
                delta="AAAA",
            )
            await send(type="response.done", response={"id": "a-reply"})
            greeted.set()

    run_openai_call(monkeypatch, answer=greet, hang_up_after=greeted)

    trace.get_tracer_provider().force_flush()
    (greeting,) = [span for span in collector.get_finished_spans() if span.name == "llm_response"]
    assert greeting.attributes["gen_ai.response.time_to_first_chunk"] > 0.1


def test_a_call_ends_when_the_voice_model_reports_an_error(monkeypatch):
    async def refuse(sent, send):
        if sent == "response.create":
            await send(
                type="error",
                error={
                    "type": "insufficient_quota",
                    "code": "credit_balance_exhausted",
                    "message": "You have no credits remaining.",
                },
            )

    assert run_openai_call(monkeypatch, answer=refuse) == ["ended"]


SPOKEN = {"status": "completed", "output": [{"type": "message", "role": "assistant"}]}
TOOL_CALL = {
    "status": "completed",
    "output": [{"type": "function_call", "name": "end_call", "call_id": "a-tool-call"}],
}
FAILED = {"status": "failed"}


@pytest.mark.parametrize(
    "replies, goes_on",
    [
        ([SPOKEN, FAILED], True),
        ([FAILED], False),
        ([SPOKEN, FAILED, FAILED], False),
        ([TOOL_CALL, FAILED], False),
        ([SPOKEN, FAILED, TOOL_CALL, FAILED], False),
    ],
)
def test_a_failed_reply_ends_a_call_only_as_the_greeting_or_the_second_in_a_row(
    monkeypatch, replies, goes_on
):
    replied = asyncio.Event()

    async def reply(sent, send):
        if sent == "response.create":
            for response in replies:
                await send(type="response.done", response={"id": "a-reply", **response})
            await asyncio.sleep(0.3)
            replied.set()

    actions = run_openai_call(monkeypatch, answer=reply, hang_up_after=replied if goes_on else None)

    assert actions == ["ended"]


def test_a_failed_reply_that_a_call_outlives_passes_over_no_other_error(monkeypatch):
    async def reply(sent, send):
        if sent == "response.create":
            await send(type="response.done", response={"id": "a-greeting", **SPOKEN})
            await send(type="response.done", response={"id": "a-reply", **FAILED})
            await send(type="error", error={"type": "server_error", "message": "It broke."})

    assert run_openai_call(monkeypatch, answer=reply) == ["ended"]
