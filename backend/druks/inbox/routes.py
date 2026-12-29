from operator import attrgetter

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime

from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep

from . import reads, schemas

router = APIRouter(prefix="/api/inbox", tags=["inbox"])


@router.get("/waiting")
async def get_waiting_counts(
    session: SessionDep, response: Response, account: Account = Depends(current_account)
) -> schemas.WaitingCounts:
    response.headers["Cache-Control"] = "no-store"
    return await reads.get_waiting_counts(session, account)


@router.get("/needs-you")
async def list_needs_you(
    session: SessionDep, response: Response, account: Account = Depends(current_account)
) -> list[schemas.NeedsYouItem]:
    response.headers["Cache-Control"] = "no-store"
    items = [
        *await reads.list_workflow_questions(session, account),
        *await reads.list_chat_questions(session, account),
        *await reads.list_login_notices(session, account),
        *await reads.list_lesson_proposals(session, account),
    ]
    return sorted(items, key=attrgetter("asked_at"), reverse=True)


@router.get("/updates")
async def list_updates(
    session: SessionDep, response: Response, account: Account = Depends(current_account)
) -> list[schemas.InboxUpdate]:
    response.headers["Cache-Control"] = "no-store"
    items = [
        *await reads.list_workflow_updates(session, account),
        *await reads.list_finished_updates(session, account),
    ]
    if account.is_admin:
        items.extend(await reads.list_file_updates(session, account))
        items.extend(await reads.list_skill_updates(session))
    return sorted(items, key=attrgetter("at"), reverse=True)


@router.get("/done")
async def list_done(
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
    before: AwareDatetime | None = None,
    before_id: str | None = None,
    limit: int = Query(30, ge=1, le=100),
) -> schemas.InboxDonePage:
    response.headers["Cache-Control"] = "no-store"
    if bool(before) != bool(before_id):
        raise HTTPException(422, "Send both the time and the id of the last item.")
    cursor = (before, before_id) if before and before_id else None
    # One item more than the page tells if there is another page.
    items = [
        *await reads.list_answers(session, account, before=cursor, limit=limit + 1),
        *await reads.list_resolved_notices(session, account, before=cursor, limit=limit + 1),
    ]
    items.sort(key=attrgetter("done_at", "id"), reverse=True)
    return schemas.InboxDonePage(items=items[:limit], has_more=len(items) > limit)
