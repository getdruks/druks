import asyncio
import json

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.websockets import WebSocketState

from druks.accounts.dependencies import require_operator
from druks.accounts.models import Account
from druks.browser.login import is_same_origin
from druks.database import get_session, session_scope
from druks.durable import engine
from druks.redis import get_client

from .constants import EVENTS_KEY
from .models import Conversation
from .schemas import ConversationDetailResponse
from .service import deliver

# The server mounts this router itself: the app loader's identity gate reads an HTTP
# request, and a WebSocket upgrade has none.
router = APIRouter(prefix="/api/apps/chat", tags=["chat"])


@router.websocket("/conversations/{conversation_id}/ws")
async def conversation_socket(websocket: WebSocket, conversation_id: str) -> None:
    if not is_same_origin(websocket):
        await websocket.close(code=1008)
        return
    async with session_scope(websocket.app.state.engine) as session:
        try:
            account = await require_operator(session, websocket)
        except HTTPException:
            await websocket.close(code=1008)
            return
        conversation = await Conversation.get_for_account(
            session, conversation_id, account, include_deleted=True
        )
        if not conversation:
            await websocket.close(code=1008)
            return
    await websocket.accept()
    if conversation.is_active:
        await engine.start_workflow(deliver, conversation_id)
    try:
        async with asyncio.TaskGroup() as group:
            streaming = group.create_task(stream_conversation(websocket, conversation_id, account))
            # The page never sends: receive() returns when it leaves.
            await websocket.receive()
            streaming.cancel()
    except* WebSocketDisconnect:
        pass


async def stream_conversation(websocket: WebSocket, conversation_id: str, account: Account) -> None:
    position = "0-0"
    events = [{"type": "messages"}]
    # The cancel of this task can get lost. redis-py sends each command in asyncio.wait_for,
    # which on Python 3.11 drops a cancel that comes as the command ends.
    while websocket.client_state != WebSocketState.DISCONNECTED:
        for event in events:
            if event["type"] == "messages":
                async with get_session(websocket.app.state.engine) as session:
                    conversation = await Conversation.get_for_account(
                        session, conversation_id, account, include_deleted=True
                    )
                    if not conversation:
                        await websocket.close(code=1008)
                        return
                    await session.refresh(conversation, ["cost_usd", "messages"])
                    snapshot = ConversationDetailResponse.model_validate(conversation)
                    await session.commit()
                await websocket.send_json({"type": "snapshot", **jsonable_encoder(snapshot)})
            else:
                await websocket.send_json(event)
        batches = await get_client().xread(
            {EVENTS_KEY.format(conversation_id=conversation_id): position}, count=128, block=1000
        )
        events = []
        for _key, entries in batches:
            for cursor, fields in entries:
                events.append(json.loads(fields[b"event"]))
                position = cursor
