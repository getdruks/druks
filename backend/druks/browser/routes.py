import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, WebSocket

from druks.accounts.dependencies import (
    current_account,
    current_admin_account,
    current_session_account,
    require_operator,
)
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.browser import exceptions
from druks.browser.agent_browsers import AgentBrowser
from druks.browser.constants import MAX_PAYLOAD_BYTES, PAYLOAD_WARNING_BYTES
from druks.browser.enums import BrowserSessionPayloadFormat
from druks.browser.login import LoginWindow, is_same_origin
from druks.browser.models import StoredBrowserSession
from druks.browser.schemas import BrowserSessionResponse
from druks.database import session_scope
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.registry import iter_browser_sessions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/browser-sessions", tags=["browser-sessions"])
# The browser tools of Druks' MCP server, which an agent call's key allows.
# Docstrings are the tool descriptions and operation_id is the tool name.
agent_browser_router = APIRouter(prefix="/api/browser", tags=["browser"])


def _profile_entry(profile: StoredBrowserSession, owner: str, account: Account) -> dict:
    return {
        "id": profile.id,
        "site": profile.site,
        "status": profile.status,
        "owner": owner,
        "is_own": profile.account_id == account.id,
        "is_shared": profile.is_shared,
        "is_read_only": profile.is_read_only,
        "apps": [],
        "payload_format": profile.payload_format,
        "created_at": profile.created_at,
        "last_refreshed_at": profile.last_refreshed_at,
        "last_used_at": profile.last_used_at,
    }


@router.get("", response_model=list[BrowserSessionResponse])
async def list_browser_sessions(session: SessionDep, account: Account = Depends(current_account)):
    profiles = {
        profile.id: _profile_entry(profile, owner, account)
        for profile, owner in await StoredBrowserSession.list_for_account(session, account)
    }
    sites = {}
    for declaration in iter_browser_sessions():
        profile = None
        if not declaration.anonymous:
            profile = await StoredBrowserSession.lookup(
                session, account_id=account.id, host=declaration.site
            )
        if profile:
            entry = profiles[profile.id]
        else:
            entry = sites.setdefault(
                (declaration.site, declaration.initial_status),
                {"site": declaration.site, "status": declaration.initial_status, "apps": []},
            )
        if declaration.app not in entry["apps"]:
            entry["apps"].append(declaration.app)
    return [*profiles.values(), *sites.values()]


@router.post("", status_code=201, response_model=BrowserSessionResponse)
async def create_browser_session(
    session: SessionDep,
    site: str = Body(...),
    is_shared: bool = Body(False, alias="isShared"),
    is_read_only: bool = Body(True, alias="isReadOnly"),
    account: Account = Depends(current_admin_account),
):
    profile = await StoredBrowserSession.create(
        session, account=account, site=site, is_shared=is_shared, is_read_only=is_read_only
    )
    return _profile_entry(profile, account.username, account)


@router.patch("/{profile_id}", response_model=BrowserSessionResponse)
async def update_browser_session(
    session: SessionDep,
    profile_id: str,
    is_shared: bool = Body(..., alias="isShared"),
    is_read_only: bool = Body(..., alias="isReadOnly"),
    account: Account = Depends(current_session_account),
):
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    await profile.update(is_shared=is_shared, is_read_only=is_read_only)
    return _profile_entry(profile, account.username, account)


@router.delete("/{profile_id}", status_code=204)
async def delete_browser_session(
    session: SessionDep, profile_id: str, account: Account = Depends(current_session_account)
) -> None:
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    await profile.delete()
    await LoginWindow.close_for(profile.id)


@router.put("/{profile_id}/state", status_code=204)
async def upload_state(
    session: SessionDep,
    profile_id: str,
    payload_format: Annotated[BrowserSessionPayloadFormat, Query(alias="payloadFormat")],
    request: Request,
    account: Account = Depends(current_admin_account),
) -> None:
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > MAX_PAYLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Browser session payload exceeds the 256 MB limit.",
            )
    if len(payload) >= PAYLOAD_WARNING_BYTES:
        logger.warning("Browser profile %s received a %d-byte payload.", profile.id, len(payload))
    await profile.store_payload(bytes(payload), payload_format=payload_format)


@router.post("/{profile_id}/login-window", status_code=204)
async def open_login_window(
    session: SessionDep, profile_id: str, account: Account = Depends(current_admin_account)
) -> None:
    await LoginWindow.open(await StoredBrowserSession.get_for_owner(session, profile_id, account))


@router.websocket("/{profile_id}/login-window/ws")
async def login_window_socket(websocket: WebSocket, profile_id: str) -> None:
    if not is_same_origin(websocket):
        await websocket.close(code=1008)
        return
    try:
        # A socket takes no route dependency, so it checks the owner and the
        # admin itself.
        async with session_scope(websocket.app.state.engine) as session:
            account = await require_operator(session, websocket)
            await StoredBrowserSession.get_for_owner(session, profile_id, account)
        window = await LoginWindow.get_for_profile(profile_id) if account.is_admin else None
    except (HTTPException, ObjectNotFound, PermissionDenied, exceptions.BrowserApiError):
        window = None
    if not window:
        await websocket.close(code=1008)
        return
    try:
        await window.stream(websocket)
    except Exception:
        await websocket.close(code=1011)


@router.post("/{profile_id}/login-window/save", status_code=204)
async def save_login_window(
    session: SessionDep, profile_id: str, account: Account = Depends(current_admin_account)
) -> None:
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    window = await LoginWindow.get_for_profile(profile.id)
    await window.save(profile)


@router.post("/{profile_id}/login-window/cancel", status_code=204)
async def cancel_login_window(
    session: SessionDep, profile_id: str, account: Account = Depends(current_admin_account)
) -> None:
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    window = await LoginWindow.get_for_profile(profile.id)
    await window.cancel()


async def current_agent_browser(request: Request) -> AgentBrowser:
    """The browser that the calling key drives. The router's identity gate
    authenticated the key."""
    if pat := request.state.pat:
        return await AgentBrowser.get_for_key(pat.token_prefix)
    raise exceptions.AgentBrowserGoneError


AgentBrowserDep = Annotated[AgentBrowser, Depends(current_agent_browser)]


@agent_browser_router.post(
    "/navigate", operation_id="browser_navigate", openapi_extra={"x-destructive": False}
)
async def browser_navigate(
    browser: AgentBrowserDep, url: Annotated[str, Body(embed=True, description="The page to open.")]
) -> dict:
    """Open a page in the call's tab, signed in. Returns the tab and its URL."""
    async with browser.pinchtab() as pinchtab:
        return await pinchtab.navigate(url)


@agent_browser_router.post(
    "/evaluate", operation_id="browser_evaluate", openapi_extra={"x-destructive": False}
)
async def browser_evaluate(
    browser: AgentBrowserDep,
    expression: Annotated[str, Body(embed=True, description="JavaScript to run in the page.")],
) -> dict:
    """Run JavaScript in the page and return its JSON value as result. A promise
    resolves first."""
    async with browser.pinchtab() as pinchtab:
        return {"result": await pinchtab.evaluate(expression)}


@agent_browser_router.get("/snapshot", operation_id="browser_snapshot")
async def browser_snapshot(browser: AgentBrowserDep) -> dict:
    """The page's accessibility tree. Its refs name elements for browser_action."""
    async with browser.pinchtab() as pinchtab:
        return await pinchtab.snapshot()


@agent_browser_router.get("/text", operation_id="browser_text")
async def browser_text(browser: AgentBrowserDep) -> dict:
    """The page's main text."""
    async with browser.pinchtab() as pinchtab:
        return {"text": await pinchtab.text()}


@agent_browser_router.post(
    "/action", operation_id="browser_action", openapi_extra={"x-destructive": False}
)
async def browser_action(
    browser: AgentBrowserDep,
    kind: Annotated[str, Body(description="The PinchTab action, such as click or scroll.")],
    fields: Annotated[
        dict[str, object],
        Body(description="The action's fields, such as a ref from browser_snapshot."),
    ],
) -> dict:
    """One PinchTab action on the page, such as click with a ref."""
    async with browser.pinchtab() as pinchtab:
        return await pinchtab.action(kind, **fields)
