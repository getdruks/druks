import asyncio
import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse

from druks.api.dependencies import SessionDep
from druks.files.constants import INLINE_CONTENT_TYPES
from druks.files.datastructures import get_public_signature
from druks.files.models import FileRecord
from druks.files.storage import get_file_storage
from druks.models import Base
from druks.teams.dependencies import require_file_access

router = APIRouter(prefix="/api/files", tags=["files"])
external_router = APIRouter(prefix="/_external/files", tags=["files"])


@external_router.get("/{file_id}")
async def get_public_file(
    session: SessionDep, file_id: str, request: Request, expires: int, signature: str
) -> Response:
    """The file ``file_id`` with no sign-in, for a link of ``File.get_public_url`` until it
    ends."""
    expected = get_public_signature(file_id, expires)

    if (
        not hmac.compare_digest(signature.encode(), expected.encode())
        or expires <= Base.utc_now().timestamp()
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    return await get_file(session, file_id, request)


@router.get("/{file_id}", dependencies=[Depends(require_file_access)])
async def get_file(session: SessionDep, file_id: str, request: Request) -> Response:
    record = await session.get(FileRecord, file_id)
    if not record or record.deleted_at:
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


@router.get("/{file_id}/thumbnail", dependencies=[Depends(require_file_access)])
async def get_thumbnail(session: SessionDep, file_id: str) -> FileResponse:
    """The small copy of a picture, for a person who can open the file."""
    record = await session.get(FileRecord, file_id)
    if not record or record.deleted_at:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    storage = get_file_storage()
    path = storage.thumbnail_path(record.id)
    # Druks makes the small copy at the first request, so that a picture that no list
    # shows gets none.
    if not path.is_file() and record.content_type.startswith("image/"):
        await asyncio.to_thread(storage.save_thumbnail, record.id)
    if path.is_file():
        return FileResponse(
            path,
            media_type="image/png",
            headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"},
        )
    raise HTTPException(status.HTTP_404_NOT_FOUND, "thumbnail not found")
