import json
from collections.abc import AsyncIterator

from fastapi import Depends, HTTPException, Request

from druks.accounts.context import (
    current_conversation_id,
    current_schedule_id,
    current_schedule_item,
)
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.exceptions import ToolNotAvailable
from druks.schedules.constants import SCHEDULE_HEADER, SCHEDULE_ITEM_HEADER

from .constants import CONVERSATION_HEADER
from .enums import ConversationKind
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
        if not conversation:
            raise HTTPException(status_code=404, detail="Conversation not found.")
    schedule_id = request.headers.get(SCHEDULE_HEADER)
    item = None
    if schedule_id:
        try:
            item = json.loads(request.headers.get(SCHEDULE_ITEM_HEADER, "null"))
        except ValueError as error:
            raise HTTPException(422, "The item of the schedule is not JSON.") from error
        schedule = await Schedule.get_for_account(session, schedule_id, account.id)
        if (
            not schedule
            or schedule.conversation_id != conversation_id
            or item not in schedule.items
        ):
            raise HTTPException(403, "The schedule does not belong to this account and chat.")
    token = current_conversation_id.set(conversation_id)
    schedule_token = current_schedule_id.set(schedule_id)
    item_token = current_schedule_item.set(item)
    try:
        yield conversation
    finally:
        current_conversation_id.reset(token)
        current_schedule_id.reset(schedule_token)
        current_schedule_item.reset(item_token)


async def require_regular_conversation(
    conversation: Conversation | None = Depends(current_conversation),
) -> None:
    if conversation and conversation.kind == ConversationKind.PREVIEW:
        raise ToolNotAvailable("This tool is off in Try it. Use it in a regular chat.")
