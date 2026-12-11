import logging
from datetime import timedelta
from typing import Annotated

from dbos import DBOS
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from druks.accounts.context import current_schedule_id
from druks.accounts.dependencies import (
    current_account,
    current_session_account,
    require_operator,
)
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api.dependencies import SessionDep
from druks.browser import exceptions
from druks.browser.agent_browsers import AgentBrowser, get_settings_message
from druks.browser.constants import (
    MAX_PAYLOAD_BYTES,
    PAYLOAD_WARNING_BYTES,
    READ_ONLY_MESSAGE,
    SIGNED_OUT_NOTIFICATION,
    SIGNED_OUT_OWN_CARD_MESSAGE,
    SIGNED_OUT_OWN_MESSAGE,
    SIGNED_OUT_REASON,
    SIGNED_OUT_SHARED_MESSAGE,
)
from druks.browser.enums import BrowserSessionPayloadFormat
from druks.browser.login import LoginWindow, is_same_origin
from druks.browser.models import BrowserPermission, StoredBrowserSession
from druks.browser.schemas import BrowserSessionResponse
from druks.chat.constants import BROWSER_SIGNED_IN_MESSAGE
from druks.chat.dependencies import current_conversation, require_regular_conversation
from druks.chat.enums import MessageState
from druks.chat.models import Conversation, Message
from druks.chat.service import browser_card_lock, deliver, get_browser_card
from druks.database import session_scope
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.locks import lock
from druks.models import Base
from druks.notifications.models import Notification
from druks.notifications.outbox import notify_account
from druks.registry import iter_browser_sessions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/browser-sessions", tags=["browser-sessions"])
# The browser tools of Druks' MCP server: an agent call's key allows them, and a
# person's agent uses them in a Chat turn. Docstrings are the tool descriptions and
# operation_id is the tool name.
agent_browser_router = APIRouter(
    prefix="/api/browser", dependencies=[Depends(require_regular_conversation)]
)
BROWSER_TOOL_TAGS = ["agent", "browser"]


async def _list_agents(session: AsyncSession, account: Account) -> dict[str, list[dict]]:
    """The account's permissions, by profile."""
    agents: dict[str, list[dict]] = {}
    for permission, name in await BrowserPermission.list_for_account(session, account):
        agents.setdefault(permission.profile_id, []).append(
            {"id": permission.id, "agent_id": permission.agent_id, "agent_name": name}
        )
    return agents


def _profile_entry(
    profile: StoredBrowserSession, owner: str, account: Account, agents: dict[str, list[dict]]
) -> dict:
    return {
        "id": profile.id,
        "site": profile.site,
        "status": profile.status,
        "owner": owner,
        "is_own": profile.account_id == account.id,
        "is_shared": profile.is_shared,
        "is_read_only": profile.is_read_only,
        "apps": [],
        "agents": agents.get(profile.id, []),
        "payload_format": profile.payload_format,
        "created_at": profile.created_at,
        "last_refreshed_at": profile.last_refreshed_at,
        "last_used_at": profile.last_used_at,
    }


@router.get("", response_model=list[BrowserSessionResponse])
async def list_browser_sessions(session: SessionDep, account: Account = Depends(current_account)):
    agents = await _list_agents(session, account)
    profiles = {
        profile.id: _profile_entry(profile, owner, account, agents)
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


@router.get("/lookup", response_model=BrowserSessionResponse | None)
async def lookup_browser_session(
    session: SessionDep, host: str, account: Account = Depends(current_account)
):
    """The profile that serves ``host`` for the caller: their own first, else the shared one."""
    profile = await StoredBrowserSession.lookup(session, account_id=account.id, host=host)
    if not profile:
        return None
    owner = await session.get(Account, profile.account_id)
    return _profile_entry(profile, owner.username, account, await _list_agents(session, account))


@router.post("", status_code=201, response_model=BrowserSessionResponse)
async def create_browser_session(
    session: SessionDep,
    site: str = Body(...),
    is_shared: bool = Body(False, alias="isShared"),
    is_read_only: bool = Body(True, alias="isReadOnly"),
    account: Account = Depends(current_session_account),
):
    profile = await StoredBrowserSession.create(
        session, account=account, site=site, is_shared=is_shared, is_read_only=is_read_only
    )
    return _profile_entry(profile, account.username, account, {})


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
    return _profile_entry(profile, account.username, account, await _list_agents(session, account))


@router.delete("/{profile_id}", status_code=204)
async def delete_browser_session(
    session: SessionDep, profile_id: str, account: Account = Depends(current_session_account)
) -> None:
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    await profile.delete()
    await LoginWindow.close_for(profile.id)


@router.post("/{profile_id}/permissions", status_code=204)
async def allow_browser_agent(
    session: SessionDep,
    profile_id: str,
    agent_id: str | None = Body(..., alias="agentId", embed=True, min_length=1),
    account: Account = Depends(current_session_account),
) -> None:
    """Allow an agent to use the profile in the caller's chats. No agent is the Bot
    of a conversation with no saved agent."""
    profile = await StoredBrowserSession.get_for_account(session, profile_id, account)
    if agent_id and not account.can_talk_to(
        await Agent.get_for_account(session, agent_id, account)
    ):
        raise ObjectNotFound("agent", {"id": agent_id})
    await BrowserPermission.allow(
        session, account=account, profile_id=profile.id, agent_id=agent_id
    )


@router.delete("/{profile_id}/permissions/{permission_id}", status_code=204)
async def remove_browser_agent(
    session: SessionDep,
    profile_id: str,
    permission_id: str,
    account: Account = Depends(current_session_account),
) -> None:
    await BrowserPermission.remove(
        session, account=account, profile_id=profile_id, permission_id=permission_id
    )


@router.put("/{profile_id}/state", status_code=204)
async def upload_state(
    session: SessionDep,
    profile_id: str,
    payload_format: Annotated[BrowserSessionPayloadFormat, Query(alias="payloadFormat")],
    request: Request,
    account: Account = Depends(current_session_account),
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
    session: SessionDep, profile_id: str, account: Account = Depends(current_session_account)
) -> None:
    await LoginWindow.open(await StoredBrowserSession.get_for_owner(session, profile_id, account))


@router.websocket("/{profile_id}/login-window/ws")
async def login_window_socket(websocket: WebSocket, profile_id: str) -> None:
    if not is_same_origin(websocket):
        await websocket.close(code=1008)
        return
    try:
        # A socket takes no route dependency, so it checks the owner itself.
        async with session_scope(websocket.app.state.engine) as session:
            account = await require_operator(session, websocket)
            await StoredBrowserSession.get_for_owner(session, profile_id, account)
        window = await LoginWindow.get_for_profile(profile_id)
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
    session: SessionDep,
    profile_id: str,
    message_id: str | None = Body(None, alias="messageId", embed=True),
    account: Account = Depends(current_session_account),
) -> None:
    """Store the login of the window. ``messageId`` names the reply whose browser card
    opened the window: when the reply is still the newest message of its chat, and its
    card asks for the site of this profile, its agent goes on."""
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    window = await LoginWindow.get_for_profile(profile.id)
    await window.save(profile)
    if message_id:
        try:
            conversation, message = await get_browser_card(session, message_id, account)
        except ObjectNotFound:
            # The login is saved: a card that is not the person's own only gives no turn.
            return
        async with lock(browser_card_lock(conversation.id)):
            serving = await StoredBrowserSession.lookup(
                session, account_id=account.id, host=message.browser_host
            )
            is_newest = await conversation.get_newest_message_id(session) == message.id
            if serving and serving.id == profile.id and is_newest:
                await conversation.create_message(
                    session, BROWSER_SIGNED_IN_MESSAGE.format(site=profile.site), is_internal=True
                )
                await session.commit()
                await DBOS.start_workflow_async(deliver, conversation.id)


@router.post("/{profile_id}/login-window/cancel", status_code=204)
async def cancel_login_window(
    session: SessionDep, profile_id: str, account: Account = Depends(current_session_account)
) -> None:
    profile = await StoredBrowserSession.get_for_owner(session, profile_id, account)
    window = await LoginWindow.get_for_profile(profile.id)
    await window.cancel()


async def current_turn(
    request: Request,
    session: SessionDep,
    conversation: Conversation | None = Depends(current_conversation),
) -> tuple[Conversation, Message] | None:
    """The Chat turn that a key with no tool list calls in. The key of an agent call
    has none: it drives the browser of its call. A call with no key is refused."""
    pat = request.state.pat
    if not pat:
        raise exceptions.AgentBrowserGoneError
    # No list is the person's toolkit, and an empty list allows no tool.
    if pat.allowed_tools is not None:  # ast-grep-ignore: rule-2
        return None
    if current_schedule_id.get():
        raise exceptions.BrowserScheduleError
    message = conversation and await conversation.get_unanswered_message(session)
    if not message or message.state != MessageState.DELIVERED:
        raise exceptions.BrowserOutsideTurnError
    return conversation, message


TurnDep = Annotated[tuple[Conversation, Message] | None, Depends(current_turn)]


async def current_agent_browser(request: Request, turn: TurnDep) -> AgentBrowser:
    """The browser that the calling key drives: its call's browser, or in a Chat
    turn the browser of the turn's last browser_navigate."""
    if turn:
        conversation, message = turn
        return await AgentBrowser.get_for_turn(conversation.id, message.id)
    return await AgentBrowser.get_for_key(request.state.pat.token_prefix)


AgentBrowserDep = Annotated[AgentBrowser, Depends(current_agent_browser)]


@agent_browser_router.post(
    "/navigate",
    operation_id="browser_navigate",
    tags=BROWSER_TOOL_TAGS,
    openapi_extra={"x-destructive": False},
)
async def browser_navigate(
    request: Request,
    session: SessionDep,
    turn: TurnDep,
    url: Annotated[str, Body(embed=True, description="The page to open.")],
) -> dict:
    """Open a page in the browser's tab, signed in. Returns the tab and its URL. In a
    chat, the page opens with the login of the person who asks, and the turn keeps one
    browser for each site until it ends. The other browser tools act on the browser of
    the last page that this tool opened. When the person has not allowed you or has no
    login, the answer says what to tell the person, and you end your turn. In a chat, when
    the login is read only, the answer says so in readOnly: tell the person before you try
    to act."""
    if turn:
        conversation, message = turn
        browser = await AgentBrowser.navigate_in_turn(
            session, conversation=conversation, message=message, url=url
        )
    else:
        browser = await AgentBrowser.get_for_key(request.state.pat.token_prefix)
    async with browser.pinchtab() as pinchtab:
        page = await pinchtab.navigate(url)
    if browser.is_read_only:
        page["readOnly"] = READ_ONLY_MESSAGE
    return page


@agent_browser_router.post(
    "/sign-in",
    operation_id="browser_sign_in",
    tags=["agent"],
    openapi_extra={"x-destructive": False},
)
async def browser_sign_in(
    session: SessionDep, turn: TurnDep, account: Account = Depends(current_account)
) -> dict:
    """Report that the site signed out the login of the browser that browser_navigate
    opened last in this chat turn. The browser closes. The answer says what to tell
    the person, and you end your turn."""
    conversation, message = turn
    browser = await AgentBrowser.get_for_turn(conversation.id, message.id)
    profile = await session.get(
        StoredBrowserSession, browser.profile_id, options=[defer(StoredBrowserSession.payload)]
    )
    await AgentBrowser.close_in_turn(conversation.id, message.id, profile.site)
    if profile.account_id == account.id:
        await profile.mark_stale()
        if conversation.has_cards:
            return {"result": SIGNED_OUT_OWN_CARD_MESSAGE.format(site=profile.site)}
        ending = get_settings_message(
            profile.site, conversation.agent_id, purpose="to sign in again", action="sign in"
        )
        return {"result": SIGNED_OUT_OWN_MESSAGE.format(site=profile.site, ending=ending)}
    # One notification for an owner a day, whichever of their profiles it names.
    if not await Notification.list_for_account(
        session,
        profile.account_id,
        reason=SIGNED_OUT_REASON,
        since=Base.utc_now() - timedelta(hours=24),
        limit=1,
    ):
        await notify_account(
            session,
            profile.account_id,
            reason=SIGNED_OUT_REASON,
            body=SIGNED_OUT_NOTIFICATION.format(site=profile.site),
            path="/settings/connections?tab=browser",
        )
    ending = get_settings_message(
        profile.site,
        conversation.agent_id,
        purpose="to make a login of their own with New profile",
        action="sign in",
    )
    return {"result": SIGNED_OUT_SHARED_MESSAGE.format(site=profile.site, ending=ending)}


@agent_browser_router.post(
    "/evaluate",
    operation_id="browser_evaluate",
    tags=BROWSER_TOOL_TAGS,
    openapi_extra={"x-destructive": False},
)
async def browser_evaluate(
    browser: AgentBrowserDep,
    expression: Annotated[str, Body(embed=True, description="JavaScript to run in the page.")],
) -> dict:
    """Run JavaScript in the page and return its JSON value as result. A promise
    resolves first. In a chat, the page is the one that browser_navigate opened last."""
    async with browser.pinchtab() as pinchtab:
        return {"result": await pinchtab.evaluate(expression)}


@agent_browser_router.get("/snapshot", operation_id="browser_snapshot", tags=BROWSER_TOOL_TAGS)
async def browser_snapshot(browser: AgentBrowserDep) -> dict:
    """The page's accessibility tree. Its refs name elements for browser_action. In a
    chat, the page is the one that browser_navigate opened last."""
    async with browser.pinchtab() as pinchtab:
        return await pinchtab.snapshot()


@agent_browser_router.get("/text", operation_id="browser_text", tags=BROWSER_TOOL_TAGS)
async def browser_text(browser: AgentBrowserDep) -> dict:
    """The page's main text. In a chat, the page is the one that browser_navigate
    opened last."""
    async with browser.pinchtab() as pinchtab:
        return {"text": await pinchtab.text()}


@agent_browser_router.post(
    "/action",
    operation_id="browser_action",
    tags=BROWSER_TOOL_TAGS,
    openapi_extra={"x-destructive": False},
)
async def browser_action(
    browser: AgentBrowserDep,
    kind: Annotated[str, Body(description="The PinchTab action, such as click or scroll.")],
    fields: Annotated[
        dict[str, object],
        Body(description="The action's fields, such as a ref from browser_snapshot."),
    ],
) -> dict:
    """One PinchTab action on the page, such as click with a ref. In a chat, the page
    is the one that browser_navigate opened last."""
    async with browser.pinchtab() as pinchtab:
        return await pinchtab.action(kind, **fields)
