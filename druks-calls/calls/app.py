import asyncio
import os

import httpx
from fastapi import FastAPI, WebSocket
from opentelemetry import trace

from .call import Call
from .tracing import init_tracing

# A public number is a paid minute for anyone who dials it, so the live calls have a cap.
MAX_CALLS = 10

init_tracing()
app = FastAPI()
call_slots = asyncio.Semaphore(MAX_CALLS)


@app.get("/healthz")
async def get_health() -> dict:
    return {"status": "ok"}


@app.websocket("/_calls/{token}")
@trace.get_tracer(__name__).start_as_current_span("call")
async def take_call(websocket: WebSocket, token: str) -> None:
    """Run the call of a Twilio stream when Druks picks it up. Druks checks the token and
    Twilio's signature on the handshake."""
    if call_slots.locked():
        await websocket.close(code=1013)
        return
    # Without DRUKS_URL, only the proxy in front of this loopback server sets the header.
    druks_url = os.environ.get("DRUKS_URL") or websocket.headers.get("x-druks-url")
    if not druks_url:
        await websocket.close(code=1008)
        return
    async with call_slots, httpx.AsyncClient(base_url=druks_url, timeout=10) as druks:
        call = Call(druks=druks, token=token)
        signature = websocket.headers.get("x-twilio-signature", "")
        answer = await call.post("pickup", signature=signature)
        if answer.is_success:
            await websocket.accept()
            await call.run(websocket=websocket, pickup=answer.json())
            return
        await websocket.close(code=1008)
