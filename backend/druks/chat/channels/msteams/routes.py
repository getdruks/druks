import json
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from druks.accounts.dependencies import current_session_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.redis import get_client
from druks.services.exceptions import OauthPageError
from druks.services.microsoft_teams import MicrosoftTeams

from .channel import MsteamsChannel
from .constants import LINK_KEY

router = APIRouter(prefix="/services/msteams")


@router.get("/link/{token}")
async def link_account(
    session: SessionDep,
    token: str,
    has_connected: bool = False,
    account: Account = Depends(current_session_account),
) -> RedirectResponse:
    """Answer the message that the link holds, once the signed-in person connects the
    Microsoft account that wrote it. Anyone else who opens the link connects only their
    own Microsoft account."""
    held_activity = await get_client().get(LINK_KEY.format(token=token))
    if not held_activity:
        raise OauthPageError("This link expired. Write to the bot again.", status_code=410)
    activity = json.loads(held_activity)
    card = await MicrosoftTeams.get()
    linked_account = await MsteamsChannel.lookup_account(session, card, activity)
    if not linked_account and not has_connected:
        link_page = quote(
            f"/api/apps/chat/services/msteams/link/{token}?has_connected=true", safe=""
        )
        return RedirectResponse(f"/api/oauth/microsoft_teams/connect?next={link_page}")
    if linked_account and linked_account.id == account.id:
        conversation = await MsteamsChannel.route_message(session, card, activity)
        await get_client().delete(LINK_KEY.format(token=token))
        # A message for an agent that the person cannot talk to gets the refusal in Teams,
        # and a file that Teams does not give gets a note there.
        if conversation:
            return RedirectResponse(f"/chat/{conversation.id}")
    return RedirectResponse("/chat")
