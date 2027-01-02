from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy import Row

from druks.accounts.dependencies import current_admin_account, current_session_account
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api.dependencies import SessionDep
from druks.catalog import Catalog
from druks.chat.enums import BotAccess, ConversationSource
from druks.chat.models import Conversation
from druks.exceptions import ObjectNotFound
from druks.secrets.models import VaultSecret
from druks.services.twilio import Twilio
from druks.teams.dependencies import check_app, require_named_app_access

from .channel import CallsChannel
from .schemas import CallResponse, LineResponse, LinkedNumberResponse, UnlinkedNumberResponse

router = APIRouter(prefix="/services/twilio", dependencies=[Depends(current_session_account)])


async def require_number_access(
    request: Request, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    """The caller must be able to use the number's app or see its agent."""
    number_id = request.path_params["number_id"]
    connection = await Twilio.get_connection(session, number_id)
    not_found_error = ObjectNotFound("number", {"id": number_id})
    if not connection:
        raise not_found_error
    if app := connection.identity.get("app"):
        await check_app(account, app, not_found_error)
    else:
        agent = await Agent.get_for_number(session, number_id)
        if not agent or not agent.is_visible_to(account):
            raise not_found_error


@router.get(
    "/numbers",
    response_model=list[LinkedNumberResponse],
    response_model_by_alias=True,
    dependencies=[Depends(require_named_app_access)],
)
async def list_numbers(session: SessionDep, app: str) -> list[VaultSecret]:
    """An app's phone numbers, removed ones included."""
    return await Twilio.list_connections(session, app)


@router.get(
    "/numbers/unlinked", response_model=list[UnlinkedNumberResponse], response_model_by_alias=True
)
async def list_unlinked_numbers(session: SessionDep) -> list[dict]:
    """The Twilio account's numbers that are free to link."""
    return await Twilio.list_unlinked_numbers(session)


@router.post(
    "/numbers",
    status_code=201,
    response_model=LinkedNumberResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def link_number(
    session: SessionDep,
    app: Annotated[str, Body(embed=True)],
    sid: Annotated[str, Body(embed=True)],
) -> VaultSecret:
    """Link a Twilio number to an app's public Bot. The number gets its own bot account."""
    catalog = await Catalog.current(session)
    if app not in catalog.apps:
        raise HTTPException(404, f"Druks has no app {app!r}. Select an installed app.")
    bot = catalog.get_bot(app)
    if not bot or bot.access != BotAccess.PUBLIC:
        raise HTTPException(
            404, f"App {app!r} declares no public Bot. Select an app that declares a public Bot."
        )
    return await CallsChannel.link_number(session, sid=sid, app=app)


@router.delete(
    "/numbers/{number_id}", status_code=204, dependencies=[Depends(current_admin_account)]
)
async def remove_number(session: SessionDep, number_id: str) -> None:
    connection = await Twilio.get_connection(session, number_id)
    if connection and "app" in connection.identity:
        # The delete is idempotent. A second delete finds the number removed.
        if connection.is_live:
            await Twilio.unlink(session, connection, "user")
        return
    raise HTTPException(404, "The number does not exist. Choose one of the numbers of the app.")


@router.get(
    "/numbers/{number_id}/calls",
    response_model=list[CallResponse],
    response_model_by_alias=True,
    dependencies=[Depends(require_number_access)],
)
async def list_calls(session: SessionDep, number_id: str) -> list[Row]:
    """The calls that the number's account owns."""
    return await CallsChannel.list_calls(session, number_id)


@router.get(
    "/numbers/{number_id}/calls/{call_id}",
    response_model=list[LineResponse],
    response_model_by_alias=True,
    dependencies=[Depends(require_number_access)],
)
async def list_lines(session: SessionDep, number_id: str, call_id: str) -> list[Row]:
    """A call's transcript: what the caller and the assistant said, in order."""
    call = await Conversation.get_or_none(session, call_id)
    if call and call.source == ConversationSource.CALL and call.connection_id == number_id:
        return await CallsChannel.list_lines(session, call_id)
    raise HTTPException(404, "The call does not exist. Choose one of the calls of the number.")
