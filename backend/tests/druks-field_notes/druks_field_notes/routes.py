from typing import Annotated

from druks.accounts import Account, current_account
from druks.chat import BotUser
from fastapi import APIRouter, Body, Depends, status

from druks_field_notes.models import Note
from druks_field_notes.schemas import NoteSummary
from druks_field_notes.workflows import Summarize

# Every APIRouter that this module declares mounts under /api/apps/field_notes.
router = APIRouter(prefix="/notes")


@router.get("", response_model=list[NoteSummary], response_model_by_alias=True)
async def list_notes() -> list[Note]:
    return await Note.list_recent()


@router.post("", status_code=status.HTTP_201_CREATED, operation_id="write_note")
async def write_note(
    body: Annotated[str, Body(embed=True)], account: Account = Depends(current_account)
) -> dict[str, int]:
    note = await Note.create(body=body, written_by=account.username)
    await Summarize.dispatch(note=note)
    return {"id": note.id}


@router.post("/jotted", tags=["bot"], operation_id="jot_note")
async def jot_note(body: Annotated[str, Body(embed=True)], user: BotUser) -> dict[str, int]:
    """Save a note for the person who writes it, under their name."""
    note = await Note.create(body=f"{user.name}: {body}")
    return {"id": note.id}


@router.post("/{note_id}/body", operation_id="edit_note")
async def edit_note(note_id: int, body: Annotated[str, Body(embed=True)]) -> dict[str, str]:
    note = await Note.get(id=note_id)
    await note.save_body(body)
    return {"message": f"Note {note.id} saved."}


@router.post("/{note_id}/gist", operation_id="clear_gist")
async def clear_gist(note_id: int) -> dict[str, str]:
    note = await Note.get(id=note_id)
    await note.save_gist("")
    return {"result": "cleared"}


@router.post(
    "/{note_id}/archive", status_code=status.HTTP_204_NO_CONTENT, operation_id="archive_note"
)
async def archive_note(note_id: int, account: Account = Depends(current_account)) -> None:
    note = await Note.get(id=note_id)
    await note.archive(account.username)
