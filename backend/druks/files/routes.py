from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from sqlalchemy import select

from druks.api.dependencies import SessionDep
from druks.chat.models import Conversation, Message
from druks.files import File
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.models import FileRecord
from druks.files.storage import get_file_storage
from druks.teams.dependencies import require_file_access

router = APIRouter(prefix="/api/files", tags=["files"])


@router.get("/{file_id}", dependencies=[Depends(require_file_access)])
async def get_file(session: SessionDep, file_id: str, request: Request) -> Response:
    record = await session.get(FileRecord, file_id)
    if not record or record.deleted_at:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    if await session.scalar(
        select(Conversation.id)
        .where(
            Conversation.deleted_at.is_not(None),
            (Conversation.session_file == File(id=file_id))
            | Conversation.id.in_(
                select(Message.conversation_id).where(Message.file == File(id=file_id))
            ),
        )
        .limit(1)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    path = get_file_storage().path(record.id)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file content missing")

    # An ETag is quoted on the wire (RFC 9110).
    etag = f'"{record.sha256}"'
    headers = {
        "Cache-Control": "no-cache",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    validators = {
        validator.strip() for validator in request.headers.get("if-none-match", "").split(",")
    }
    if etag in validators or f"W/{etag}" in validators or "*" in validators:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    if record.content_type in INLINE_CONTENT_TYPES:
        disposition = "inline"
    else:
        disposition = "attachment"
    return FileResponse(
        path,
        media_type=record.content_type,
        filename=record.name,
        content_disposition_type=disposition,
        headers=headers,
    )
