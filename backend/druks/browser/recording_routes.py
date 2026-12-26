from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from sqlalchemy import Row

from druks.accounts.dependencies import (
    current_account,
    current_session_account,
    require_operator,
)
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.browser.agent_browsers import AgentBrowser
from druks.browser.login import is_same_origin, stream_screen
from druks.browser.models import BrowserEntry, BrowserRecording
from druks.browser.schemas import BrowserRecordingDetail, BrowserRecordingResponse
from druks.database import session_scope
from druks.durable.schemas import get_display_label
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError

router = APIRouter(prefix="/api/browsers/recordings", tags=["browser-recordings"])


def _describe_recording(row: Row, browser: AgentBrowser | None) -> dict:
    recording = row.BrowserRecording
    title, agent = row.title, row.agent
    if row.run_id:
        title = row.subject_key or get_display_label(row.kind)
        agent = get_display_label(row.agent)
    return {
        "id": recording.id,
        "site": recording.site,
        "profile_id": recording.profile_id,
        "conversation_id": recording.conversation_id,
        "agent_call_id": recording.agent_call_id,
        "run_id": row.run_id,
        "title": title,
        "agent": agent,
        "started_at": recording.started_at,
        "expires_at": recording.expires_at,
        "is_open": bool(browser),
        "has_shared_logins": recording.has_shared_logins,
        "has_screen": bool(browser and not browser.is_headless),
        "can_delete": row.can_delete,
    }


@router.get("", response_model=list[BrowserRecordingResponse])
async def list_browser_recordings(
    session: SessionDep,
    site: Annotated[str | None, Query()] = None,
    conversation_id: Annotated[str | None, Query(alias="conversationId")] = None,
    agent_call_id: Annotated[str | None, Query(alias="agentCallId")] = None,
    account: Account = Depends(current_account),
):
    rows = await BrowserRecording.list_for_account(
        session,
        account,
        site=site,
        conversation_id=conversation_id,
        agent_call_id=agent_call_id,
    )
    recordings = [row.BrowserRecording for row in rows]
    browsers = await AgentBrowser.list_open(recordings)
    summaries = await BrowserEntry.list_summaries(
        session, [recording.id for recording in recordings]
    )
    return [
        {
            **_describe_recording(row, browsers.get(row.BrowserRecording.id)),
            "screenshot": summaries[row.BrowserRecording.id].screenshot,
            "duration": summaries[row.BrowserRecording.id].duration,
        }
        for row in rows
    ]


@router.get("/{recording_id}", response_model=BrowserRecordingDetail)
async def get_browser_recording(
    session: SessionDep, recording_id: str, account: Account = Depends(current_account)
):
    row = await BrowserRecording.get_for_account(session, recording_id, account)
    browsers = await AgentBrowser.list_open([row.BrowserRecording])
    entries = await BrowserEntry.list_for_recording(session, recording_id)
    return {
        **_describe_recording(row, browsers.get(recording_id)),
        "screenshot": next((entry.screenshot for entry in entries if entry.screenshot), None),
        "duration": entries[-1].elapsed + entries[-1].duration,
        "entries": entries,
    }


@router.delete("/{recording_id}", status_code=204)
async def delete_browser_recording(
    session: SessionDep, recording_id: str, account: Account = Depends(current_session_account)
) -> None:
    row = await BrowserRecording.get_for_account(session, recording_id, account)
    if not row.can_delete:
        raise PermissionDenied(
            "Only the owner of the chat or the profile, or an admin, can delete this recording."
        )
    if recording_id in await AgentBrowser.list_open([row.BrowserRecording]):
        raise ValidationError("The browser is open. Delete the recording after it closes.")
    await row.BrowserRecording.delete()


@router.websocket("/{recording_id}/ws")
async def recording_socket(websocket: WebSocket, recording_id: str) -> None:
    if not is_same_origin(websocket):
        await websocket.close(code=1008)
        return
    try:
        # A socket takes no route dependency, so it checks the account itself.
        async with session_scope(websocket.app.state.engine) as session:
            account = await require_operator(session, websocket)
            row = await BrowserRecording.get_for_account(session, recording_id, account)
        browsers = await AgentBrowser.list_open([row.BrowserRecording])
        browser = browsers.get(recording_id)
    except (HTTPException, ObjectNotFound, PermissionDenied):
        browser = None
    if not browser or browser.is_headless:
        await websocket.close(code=1008)
        return
    await stream_screen(websocket, browser.host_id)
