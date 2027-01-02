from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import StringConstraints

from druks.accounts.dependencies import current_admin_account, current_session_account
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.catalog import Catalog
from druks.chat.enums import BotAccess
from druks.secrets.models import VaultSecret
from druks.teams.dependencies import require_named_app_access

from .constants import TEST_PHONE_PATTERN
from .schemas import QrResponse, SessionResponse
from .services import Waha

router = APIRouter(prefix="/services/waha", dependencies=[Depends(current_session_account)])


@router.get(
    "/sessions",
    response_model=list[SessionResponse],
    response_model_by_alias=True,
    dependencies=[Depends(require_named_app_access)],
)
async def list_sessions(
    session: SessionDep, app: str, account: Account = Depends(current_session_account)
) -> list[SessionResponse]:
    """The numbers of an app."""
    numbers = []
    catalog = await Catalog.current(session)
    for connection in await Waha.list_sessions(session, app=app):
        number = SessionResponse.model_validate(connection)
        if (
            connection.account.kind == AccountKind.BOT
            and catalog.get_bot(connection.identity["app"]).access == BotAccess.PRIVATE
        ):
            number.is_phone_paired = account.id in connection.identity["operators"].values()
        numbers.append(number)
    return numbers


@router.post(
    "/sessions",
    status_code=201,
    response_model=SessionResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def link_session(session: SessionDep, app: Annotated[str, Body(embed=True)]) -> VaultSecret:
    """Link a number for the Bot of an app."""
    catalog = await Catalog.current(session)
    if app not in catalog.apps:
        raise HTTPException(404, f"Druks has no app {app!r}. Select an installed app.")
    bot = catalog.get_bot(app)
    if not bot:
        raise HTTPException(404, f"App {app!r} declares no Bot. Select an app that declares a Bot.")
    owner = await Account.create_for_bot(session, AccountKind.BOT)
    if bot.access == BotAccess.PRIVATE:
        identity = {"app": app, "operators": {}}
    else:
        admin = await Account.create_for_bot(session, AccountKind.BOT_ADMIN)
        identity = {
            "app": app,
            "admin": {"account_id": admin.id},
            "is_open": False,
            "test_phones": [],
        }
    return await Waha.link(session, owner, identity=identity)


@router.get(
    "/sessions/{session_id}/qr",
    response_model=QrResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def get_qr(session: SessionDep, session_id: str) -> dict[str, str]:
    connection = await Waha.get_session(session, session_id)
    if connection and connection.is_live:
        client = await Waha.get_client(session, connection)
        return await client.get_qr()
    raise HTTPException(404, "The session does not exist. Choose one of the sessions of the app.")


@router.patch(
    "/sessions/{session_id}",
    response_model=SessionResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def update_session(
    session: SessionDep,
    session_id: str,
    is_open: Annotated[bool, Body(alias="isOpen")],
    test_phones: Annotated[
        list[Annotated[str, StringConstraints(pattern=TEST_PHONE_PATTERN)]],
        Body(alias="testPhones"),
    ],
) -> VaultSecret:
    """Set whether a public number answers anyone, and the test phones that it answers
    while it is closed."""
    catalog = await Catalog.current(session)
    connection = await Waha.get_session(session, session_id)
    if (
        connection
        and connection.is_live
        and catalog.get_bot(connection.identity["app"]).access == BotAccess.PUBLIC
    ):
        connection.identity = {
            **connection.identity,
            "is_open": is_open,
            "test_phones": test_phones,
        }
        return connection
    raise HTTPException(404, "The session does not exist. Choose one of the sessions of the app.")


@router.post(
    "/sessions/{session_id}/relink",
    response_model=SessionResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def relink_session(session: SessionDep, session_id: str) -> VaultSecret:
    """Link a number again after it lost its link."""
    connection = await Waha.get_session(session, session_id)
    if connection and connection.is_live:
        await Waha.relink(session, connection)
        return connection
    raise HTTPException(404, "The session does not exist. Choose one of the sessions of the app.")


@router.delete(
    "/sessions/{session_id}", status_code=204, dependencies=[Depends(current_admin_account)]
)
async def remove_session(session: SessionDep, session_id: str) -> None:
    connection = await Waha.get_session(session, session_id)
    if not connection:
        raise HTTPException(
            404, "The session does not exist. Choose one of the sessions of the app."
        )
    # The delete is idempotent. A second delete finds the session removed.
    if connection.is_live:
        await Waha.unlink(session, connection, "user")
