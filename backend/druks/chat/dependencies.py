from collections.abc import AsyncIterator

from fastapi import Depends, HTTPException, Request

from druks.accounts.context import current_conversation_id, current_schedule_id
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.schedules.constants import SCHEDULE_HEADER

from .constants import CONVERSATION_HEADER
from .models import Conversation


async def current_conversation(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> AsyncIterator[Conversation | None]:
    """The conversation that the request header names. It must be the account's own."""
    # Schedule imports the chat package, so this import cannot be at the top.
    from druks.schedules.models import Schedule  # noqa: PLC0415

    conversation = None
    conversation_id = request.headers.get(CONVERSATION_HEADER)
    if conversation_id:
        conversation = await Conversation.get_for_account(session, conversation_id, account)
        if not conversation or conversation.deleted_at:
            raise HTTPException(
                status_code=403, detail=f"Conversation {conversation_id} is not this account's."
            )
    schedule_id = request.headers.get(SCHEDULE_HEADER)
    if schedule_id:
        schedule = await Schedule.get_for_account(session, schedule_id, account.id)
        if not schedule or schedule.conversation_id != conversation_id:
            raise HTTPException(403, "The schedule does not belong to this account and chat.")
    token = current_conversation_id.set(conversation_id)
    schedule_token = current_schedule_id.set(schedule_id)
    try:
        yield conversation
    finally:
        current_conversation_id.reset(token)
        current_schedule_id.reset(schedule_token)
