"""The reads of one agent call: its stdout and stderr, a live tail of either, and its
files. One address serves the calls of every app and of a workflow with no app."""

import mimetypes
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from fastapi.responses import FileResponse, StreamingResponse

from druks.api.dependencies import EngineDep, SessionDep
from druks.durable import reads
from druks.durable.enums import AgentCallStatus
from druks.durable.live import EventStream
from druks.durable.models import AgentCall
from druks.durable.schemas import AgentCallFiles, TranscriptChunk
from druks.teams.dependencies import require_call_access

DEFAULT_LIMIT = 64 * 1024
MAX_LIMIT = 256 * 1024
# A call that no longer runs never appends to its log again. The byte range that this
# serves is thus permanent. The cache is private, because a shared cache must not keep a
# transcript that only some accounts can read.
SETTLED_CACHE = "private, max-age=31536000, immutable"

router = APIRouter(
    prefix="/api/transcripts/{call}",
    tags=["transcripts"],
    dependencies=[Depends(require_call_access)],
)


@router.get("", response_model=TranscriptChunk, response_model_by_alias=True)
async def get_transcript(
    session: SessionDep,
    call_id: Annotated[str, Path(alias="call")],
    stream: Literal["stdout", "stderr"],
    response: Response,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
) -> TranscriptChunk:
    if offset < 0:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"offset {offset} is less than 0. Pass an offset of 0 or more.",
        )
    if not 0 < limit <= MAX_LIMIT:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"limit {limit} is not in 1..{MAX_LIMIT}. Pass a limit in that range.",
        )
    call = await AgentCall.get(session, call_id)
    if call.live_status == AgentCallStatus.RUNNING:
        response.headers["Cache-Control"] = "no-store"
    else:
        response.headers["Cache-Control"] = SETTLED_CACHE
    return reads.read_transcript_chunk(call, stream, offset=offset, limit=limit)


@router.get("/stream", response_class=StreamingResponse)
async def stream_transcript(
    session: SessionDep,
    call_id: Annotated[str, Path(alias="call")],
    stream: Literal["stdout", "stderr"],
    engine: EngineDep,
    offset: int = 0,
) -> StreamingResponse:
    if offset < 0:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"offset {offset} is less than 0. Pass an offset of 0 or more.",
        )
    # The stream ends quietly for a call that does not exist, so the route answers it.
    await AgentCall.get(session, call_id)
    return EventStream(reads.stream_transcript(engine, call_id, stream, offset=offset))


@router.get("/files", response_model=AgentCallFiles, response_model_by_alias=True)
async def list_files(
    session: SessionDep, call_id: Annotated[str, Path(alias="call")]
) -> AgentCallFiles:
    return await reads.get_agent_call_files(session, call_id)


@router.get("/files/{file_name:path}")
async def get_file(
    session: SessionDep,
    call_id: Annotated[str, Path(alias="call")],
    file_name: str,
    disposition: Literal["inline", "attachment"] = "inline",
) -> FileResponse:
    call = await AgentCall.get(session, call_id)
    resolved = call.get_file_path(file_name)
    if not resolved:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "The call has no file of this name. Name a file that its file list shows.",
        )
    media_type, _ = mimetypes.guess_type(resolved.name)
    return FileResponse(
        resolved,
        media_type=media_type or "application/octet-stream",
        filename=resolved.name if disposition == "attachment" else None,
        headers={"Cache-Control": "private"},
    )
