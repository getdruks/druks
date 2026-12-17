from collections.abc import AsyncIterator

from fastapi import Depends, HTTPException, Request

from druks.accounts.context import current_conversation_id
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.exceptions import ToolNotAvailable

from .constants import CONVERSATION_HEADER
from .enums import ConversationKind
from .models import Conversation


async def current_conversation(
    request: Request, session: SessionDep, account: Account = Depends(current_account)
) -> AsyncIterator[Conversation | None]:
    """The conversation that the request header names. It must be the account's own."""
    conversation = None
    conversation_id = request.headers.get(CONVERSATION_HEADER)
    if conversation_id:
        conversation = await Conversation.get_for_account(session, conversation_id, account)
        if not conversation:
            raise HTTPException(status_code=404, detail="Conversation not found.")
    token = current_conversation_id.set(conversation_id)
    try:
        yield conversation
    finally:
        current_conversation_id.reset(token)


async def require_regular_conversation(
    conversation: Conversation | None = Depends(current_conversation),
) -> None:
    if conversation and conversation.kind == ConversationKind.PREVIEW:
        raise ToolNotAvailable("This tool is off in Try it. Use it in a regular chat.")
