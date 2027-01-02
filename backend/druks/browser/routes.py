import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Request, WebSocket
from fastapi.websockets import WebSocketState
from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.context import current_schedule_id
from druks.accounts.dependencies import (
    current_account,
    current_session_account,
    require_operator,
)
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.browser import exceptions
from druks.browser.agent_browsers import AgentBrowser, get_card_message, get_page_host
from druks.browser.constants import (
    AGENT_BROWSER_KEY_PREFIX,
    HAS_PROFILE_MESSAGE,
    NO_PERSON_MESSAGE,
    NO_PROFILE_MESSAGE,
    NOT_SIGNED_IN_MESSAGE,
    READ_ONLY_MESSAGE,
    READ_ONLY_NEIGHBOR_MESSAGE,
    READ_ONLY_STEP_MESSAGE,
    SIGNED_OUT_NOTICE_KEY_PREFIX,
    SIGNED_OUT_NOTICE_SECONDS,
    SIGNED_OUT_NOTIFICATION,
    SIGNED_OUT_OWN_MESSAGE,
    SIGNED_OUT_SHARED_MESSAGE,
    SIGNED_OUT_SHARED_STEP_MESSAGE,
)
from druks.browser.enums import BrowserSessionStatus
from druks.browser.login import LoginWindow, is_same_origin, stream_screen
from druks.browser.models import BrowserPermission, BrowserProfile
from druks.browser.schemas import BrowserProfileResponse
from druks.catalog import Catalog
from druks.chat.dependencies import current_conversation, require_regular_conversation
from druks.chat.enums import MessageState
from druks.chat.models import Conversation
from druks.chat.service import accept_browser_card
from druks.database import session_scope
from druks.durable.enums import RunState
from druks.durable.models import Run
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.locks import lock
from druks.notifications.datastructures import LoginNoticeReason
from druks.notifications.models import Notification
from druks.notifications.outbox import notify_account
from druks.redis import get_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/browsers/profiles", tags=["browser-profiles"])
# The browser tools of Druks' MCP server: an agent call's key allows them, and a
# person's agent uses them in a Chat turn. Docstrings are the tool descriptions and
# operation_id is the tool name.
agent_browser_router = APIRouter(
    prefix="/api/browser", dependencies=[Depends(require_regular_conversation)]
)
BROWSER_TOOL_TAGS = ["agent", "browser"]


async def _list_permissions(session: AsyncSession, account: Account) -> dict[str, list[Row]]:
    """The permissions that the account gave, by profile."""
    permissions: dict[str, list[Row]] = {}
    for permission in await BrowserPermission.list_for_account(session, account):
        permissions.setdefault(permission.profile_id, []).append(permission)
    return permissions


def _profile_entry(
    profile: BrowserProfile, account: Account, permissions: dict[str, list[Row]]
) -> dict:
    return {
        "id": profile.id,
        "site": profile.site,
        "status": profile.status,
        "is_own": profile.account_id == account.id,
        "is_shared": profile.is_shared,
        "is_read_only": profile.is_read_only,
        "apps": [],
        "permissions": permissions.get(profile.id, []),
        "created_at": profile.created_at,
        "last_refreshed_at": profile.last_refreshed_at,
        "last_used_at": profile.last_used_at,
    }


@router.get("", response_model=list[BrowserProfileResponse])
async def list_browser_profiles(session: SessionDep, account: Account = Depends(current_account)):
    permissions = await _list_permissions(session, account)
    profiles = {
        profile.id: _profile_entry(profile, account, permissions)
        for profile in await BrowserProfile.list_for_account(session, account)
    }
    sites = {}
    # The pane lists sites, and a session can have none.
    browser_sessions = (await Catalog.current(session)).browser_sessions.values()
    declarations = [declaration for declaration in browser_sessions if declaration.site]
    for declaration in declarations:
        profile = await BrowserProfile.lookup(session, account=account, host=declaration.site)
        if profile:
            entry = profiles[profile.id]
        else:
            entry = sites.setdefault(
                declaration.site,
                {
                    "site": declaration.site,
                    "status": BrowserSessionStatus.NEEDS_LOGIN,
                    "apps": [],
                },
            )
        if declaration.app not in entry["apps"]:
            entry["apps"].append(declaration.app)
    return [*profiles.values(), *sites.values()]


@router.post("", status_code=201, response_model=BrowserProfileResponse)
async def create_browser_profile(
    session: SessionDep,
    site: str = Body(...),
    is_shared: bool = Body(False, alias="isShared"),
    is_read_only: bool = Body(True, alias="isReadOnly"),
    account: Account = Depends(current_session_account),
):
    """Make the caller's own profile for the site. With ``isShared``, an admin makes the
    shared profile of the installation."""
    if is_shared and not account.is_admin:
        raise PermissionDenied("Only an admin can make a shared browser profile.")
    profile = await BrowserProfile.create(
        session, account=None if is_shared else account, site=site, is_read_only=is_read_only
    )
    return _profile_entry(profile, account, {})


@router.patch("/{profile_id}", response_model=BrowserProfileResponse)
async def update_browser_profile(
    session: SessionDep,
    profile_id: str,
    is_read_only: bool = Body(..., alias="isReadOnly", embed=True),
    account: Account = Depends(current_session_account),
):
    profile = await BrowserProfile.get_for_account(session, profile_id, account)
    await profile.update(is_read_only=is_read_only)
    return _profile_entry(profile, account, await _list_permissions(session, account))


@router.delete("/{profile_id}", status_code=204)
async def delete_browser_profile(
    session: SessionDep, profile_id: str, account: Account = Depends(current_session_account)
) -> None:
    profile = await BrowserProfile.get_for_account(session, profile_id, account)
    await profile.delete()
    await Notification.resolve_notices(session, account=None, profile_id=profile.id)
    await LoginWindow.close_for(profile.id)
    # A workflow reads its profiles as soon as it has the answer, so the commit comes
    # first.
    await session.commit()
    # No sign-in to this profile can answer a workflow that waits for one. Its step
    # starts again, and it asks for the profile that it then needs.
    runs = await session.scalars(
        select(Run).where(
            Run.state == RunState.PARKED.value,
            Run.input_request["allows"].as_string() == profile.id,
        )
    )
    for run in runs.all():
        if run.is_answerable_by(account):
            await run.resume(action="continue", answered_by=account.username)


@router.delete("/{profile_id}/permissions/{permission_id}", status_code=204)
async def remove_browser_permission(
    session: SessionDep,
    profile_id: str,
    permission_id: str,
    account: Account = Depends(current_session_account),
) -> None:
    """Take back the permission that the caller gave the agent of one chat. The card of a
    chat gives a permission; no route does."""
    await BrowserPermission.remove(
        session, account=account, profile_id=profile_id, permission_id=permission_id
    )


@router.post("/{profile_id}/login-window", status_code=204)
async def open_login_window(
    session: SessionDep, profile_id: str, account: Account = Depends(current_session_account)
) -> None:
    await LoginWindow.open(await BrowserProfile.get_for_account(session, profile_id, account))


@router.websocket("/{profile_id}/login-window/ws")
async def login_window_socket(websocket: WebSocket, profile_id: str) -> None:
    if not is_same_origin(websocket):
        await _refuse_login_window(
            websocket,
            profile_id,
            "You opened Druks at an address that it does not expect. Open Druks at its own "
            "address, then reload.",
        )
        return
    try:
        # A socket takes no route dependency, so it checks the account itself.
        async with session_scope(websocket.app.state.engine) as session:
            account = await require_operator(session, websocket)
            await BrowserProfile.get_for_account(session, profile_id, account)
    except (HTTPException, ObjectNotFound, PermissionDenied, exceptions.BrowserApiError):
        await _refuse_login_window(
            websocket, profile_id, "Your account cannot open this browser profile."
        )
        return
    try:
        window = await LoginWindow.get_for_profile(profile_id)
    except exceptions.BrowserLoginWindowGoneError:
        await _refuse_login_window(
            websocket,
            profile_id,
            "No sign-in window is open for this profile. Reload the page to open a new one.",
        )
        return
    try:
        async with asyncio.timeout(window.seconds_left):
            await stream_screen(websocket, window.host_id)
    except TimeoutError:
        reason = (
            "This sign-in window waited too long, and Druks closed it. Reload the page to "
            "open a new one."
        )
        logger.warning(
            "Closed the sign-in window socket of browser profile %s: %s", profile_id, reason
        )
        if websocket.application_state == WebSocketState.CONNECTING:
            await websocket.accept()
        await websocket.close(code=1008, reason=reason)


async def _refuse_login_window(websocket: WebSocket, profile_id: str, reason: str) -> None:
    # A close before the accept reaches the browser as a 403 with no reason, so the socket
    # opens and then closes with the reason that the page shows.
    logger.warning(
        "Refused the sign-in window socket of browser profile %s from origin %s: %s",
        profile_id,
        websocket.headers.get("origin"),
        reason,
    )
    await websocket.accept()
    await websocket.close(code=1008, reason=reason)


@router.post("/{profile_id}/login-window/save", status_code=204)
async def save_login_window(
    session: SessionDep,
    profile_id: str,
    message_id: str | None = Body(None, alias="messageId", embed=True),
    run_id: str | None = Body(None, alias="runId", embed=True),
    account: Account = Depends(current_session_account),
) -> None:
    """Store the window's state as the login of the profile. ``messageId`` names the
    reply whose card opened the window: the person then accepts that card again, now
    with a Ready profile, so its agent goes on. ``runId`` names the workflow whose
    question opened the window: the save is the answer, so the workflow goes on."""
    profile = await BrowserProfile.get_for_account(session, profile_id, account)
    window = await LoginWindow.get_for_profile(profile.id)
    await window.save(profile)
    await Notification.resolve_notices(session, account=account, profile_id=profile.id)
    # The next sign-out of this profile is a new one, which the admins hear of.
    await get_client().delete(f"{SIGNED_OUT_NOTICE_KEY_PREFIX}{profile.id}")
    if run_id:
        # The workflow reads the profile as soon as it has the answer, so the commit
        # comes first.
        await session.commit()
        # A run that waits for another profile, or for another person, gets no answer.
        run = await session.scalar(
            select(Run).where(
                Run.id == run_id,
                Run.state == RunState.PARKED.value,
                Run.input_request["allows"].as_string() == profile.id,
            )
        )
        if run and run.is_answerable_by(account):
            await run.resume(action="continue", answered_by=account.username)
    if message_id:
        # The save holds the row of the profile, and a card takes the lock of its chat
        # before it reads the row. The commit lets the row go, so a save and a click at
        # once never wait for each other.
        await session.commit()
        # The profile is saved. A card that is not the person's own, or that a later
        # message answered, only gives no turn.
        with suppress(ObjectNotFound, exceptions.BrowserCardAnsweredError):
            await accept_browser_card(session, message_id, account)


@router.post("/{profile_id}/login-window/cancel", status_code=204)
async def cancel_login_window(
    session: SessionDep, profile_id: str, account: Account = Depends(current_session_account)
) -> None:
    profile = await BrowserProfile.get_for_account(session, profile_id, account)
    window = await LoginWindow.get_for_profile(profile.id)
    await window.cancel()


async def current_turn(
    request: Request,
    session: SessionDep,
    conversation: Conversation | None = Depends(current_conversation),
) -> AsyncIterator[Conversation | None]:
    """The conversation of the Chat turn that a key with no tool list calls in. The key
    of an agent call has none: it drives the browser of its call, and its request holds
    the lock of the record of that browser. A call with no key is refused."""
    pat = request.state.pat
    if not pat:
        raise exceptions.AgentBrowserGoneError
    # No list is the person's toolkit, and an empty list allows no tool.
    if pat.allowed_tools is not None:  # ast-grep-ignore: rule-2
        # A harness can call two tools at once. The second one reads the record after
        # the first one wrote the box and the logins to it.
        async with lock(f"lock:{AGENT_BROWSER_KEY_PREFIX}{pat.token_prefix}"):
            yield None
        return
    if current_schedule_id.get():
        raise exceptions.BrowserScheduleError
    message = conversation and await conversation.get_unanswered_message(session)
    if not message or message.state != MessageState.DELIVERED:
        raise exceptions.BrowserOutsideTurnError
    yield conversation


TurnDep = Annotated[Conversation | None, Depends(current_turn)]


async def current_agent_browser(
    request: Request, session: SessionDep, conversation: TurnDep
) -> AgentBrowser:
    """The browser that the calling key drives: its call's browser, or in a Chat
    turn the browser of the chat."""
    if conversation:
        return await AgentBrowser.get_for_chat(session, conversation)
    first = await AgentBrowser.get_for_key(request.state.pat.token_prefix)
    browser = await first.get_last()
    # The browser of a step starts at its first browser_navigate.
    if not browser.host_id:
        raise exceptions.AgentBrowserGoneError
    return browser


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
    conversation: TurnDep,
    url: Annotated[str, Body(embed=True, description="The page to open.")],
) -> dict:
    """Open a page in the browser's tab. A browser with a profile is signed in. Returns
    the tab and its URL. In a chat, give only the address. The chat has two browsers,
    and this tool takes the one for the site of the page. The first one holds the login
    of each signed-in browser profile of the person who asks that the person allowed
    you on in this chat. The second one holds the logins of the shared profiles, and
    the page of a site whose profile is a shared one opens there. A click in one
    browser does not sign you in to a site whose login is in the other one: open such
    a page with this tool. The other browser tools act on the browser of the last page
    that this tool opened. When that person has a signed-in profile for the site of the
    page and has not allowed you on it, the answer says what to tell the person, and
    you end your turn. A page of a site with no profile opens with nobody signed in. So
    does a page of a site whose profile nobody is signed in to, and the answer says so
    in notSignedIn. When such a page asks for a sign-in that the task needs, call
    browser_sign_in. The chat keeps a browser until 15 minutes after its last use. In
    a chat, when the browser only reads the site of the page, the answer says so in
    readOnly, and it says what to do. Outside a chat,
    when you have the tool browser_sign_in, you do a step of a workflow. A step has
    the same browsers, with the login of each signed-in browser profile that the
    workflow can use, and readOnly and notSignedIn mean the same. When the answer
    there tells you to end your turn, end it: Druks asks the person of the workflow,
    and the step starts again after the answer. The answer's screenshot is a picture
    for the person. Do not open it."""
    profile = None
    if conversation:
        browser, profile = await AgentBrowser.navigate_in_chat(
            session, conversation=conversation, url=url
        )
    else:
        key = request.state.pat
        browser = await AgentBrowser.get_for_key(key.token_prefix)
        # The browser of a step of a manifest file takes logins, as that of a chat.
        if not browser.site:
            # Only a workflow with a person behind it gets a login of a person.
            account = key.account if browser.workflow else None
            profile = await BrowserProfile.lookup(session, account=account, host=get_page_host(url))
            try:
                browser = await browser.navigate_in_step(session, account=account, profile=profile)
            except exceptions.BrowserProfileNeededError:
                return await browser.request_profile(profile)
    # The request noted each login that the browser got as used. The commit lets the
    # rows of those profiles go before the page loads.
    await session.commit()
    async with browser.pinchtab() as pinchtab:
        page = await pinchtab.navigate(url)
        # The other tools act on this browser only after its page is open.
        await browser.keep_as_last()
        address = urlsplit(page["url"])
        host = address.hostname or browser.site or ""
        page |= await browser.record(pinchtab, f"Opened {host}{address.path}")
    if browser.is_read_only:
        page["readOnly"] = READ_ONLY_STEP_MESSAGE
    elif profile and profile.is_ready and profile.is_read_only:
        page["readOnly"] = READ_ONLY_MESSAGE
    elif neighbor := browser.get_read_only_neighbor(get_page_host(url)):
        page["readOnly"] = READ_ONLY_NEIGHBOR_MESSAGE.format(site=neighbor)
    if profile and not profile.is_ready:
        page["notSignedIn"] = NOT_SIGNED_IN_MESSAGE.format(site=profile.site)
    return page


@agent_browser_router.post(
    "/sign-in",
    operation_id="browser_sign_in",
    tags=BROWSER_TOOL_TAGS,
    openapi_extra={"x-destructive": False},
)
async def browser_sign_in(
    browser: AgentBrowserDep,
    session: SessionDep,
    conversation: TurnDep,
    url: Annotated[
        str,
        Body(
            embed=True,
            description="The page that you need signed in. Give its own address, not the "
            "address of a sign-in page that the site sent you to.",
        ),
    ],
    account: Account = Depends(current_account),
) -> dict:
    """Ask the person to sign in to the site of a page. Call it when the page that
    browser_navigate opened last needs a sign-in for the task: nobody is signed in to
    the site, or the site signed the profile out. The browser stays open. In a chat, the
    answer says what to tell the person, and you end your turn. In a step of a workflow,
    the answer tells you to end your turn when Druks can ask the person of the workflow:
    the step then starts again after the sign-in. For a shared profile that the site
    signed out, and when no person stands behind the workflow, Druks asks nobody, and
    the answer says so."""
    host = get_page_host(url)
    if conversation:
        person = conversation.account
        ending = get_card_message(conversation, button="Sign in", action="signs in")
    else:
        # Only a run with a person behind it has a person to ask.
        person = account if browser.workflow else None
    profile = await BrowserProfile.lookup(session, account=person, host=host)
    if not browser.login_site:
        if profile and profile.is_ready:
            # A click can lead from a page with no profile to a site that has one.
            return {"result": HAS_PROFILE_MESSAGE.format(site=profile.site)}
        if conversation:
            if profile:
                raise exceptions.BrowserProfileNotReadyError(profile.site, profile.status, ending)
            site = BrowserProfile.get_site(host)
            return {"result": NO_PROFILE_MESSAGE.format(site=site, ending=ending)}
        if not person:
            return {"result": NO_PERSON_MESSAGE}
        # The person signs in to a profile of their own, as from the card of a chat.
        profile = await BrowserProfile.get_or_create_own(session, account=person, host=host)
        return await browser.request_profile(profile)
    # A site can send its page to the sign-in page of another site. The profile and the
    # card are those of the site that the agent opened.
    if not profile or profile.site != browser.login_site:
        raise exceptions.BrowserPageOutsideSiteError(url, browser.login_site)
    if not browser.holds(profile):
        # The person signed in again after the page opened.
        return {"result": HAS_PROFILE_MESSAGE.format(site=profile.site)}
    # The browser stays open. browser_navigate puts the new state in it after the person
    # signs in again.
    if not profile.is_shared:
        await profile.mark_stale()
        if conversation:
            return {"result": SIGNED_OUT_OWN_MESSAGE.format(site=profile.site, ending=ending)}
        return await browser.request_profile(profile)
    if not conversation:
        # The browser of a step saves its logins when the step ends. It must not save
        # the signed-out state over this login. The login stays in the record, so the
        # next browser_navigate does not put it in the browser again.
        browser.logins[profile.id]["is_signed_out"] = True
        await browser.save()
    # The agent of one person does not mark the profile that everyone uses. The admins
    # check it, and they hear of one sign-out once in SIGNED_OUT_NOTICE_SECONDS.
    notice_key = f"{SIGNED_OUT_NOTICE_KEY_PREFIX}{profile.id}"
    if await get_client().set(notice_key, 1, nx=True, ex=SIGNED_OUT_NOTICE_SECONDS):
        for admin in await Account.list_admins(session):
            # An admin with an open notice about this profile has it in the Inbox.
            notice = Notification.select_open_notices(admin).where(
                Notification.profile_id == profile.id
            )
            if not await session.scalar(notice):
                await notify_account(
                    session,
                    admin.id,
                    reason=LoginNoticeReason.SHARED_PROFILE_SIGNED_OUT,
                    profile_id=profile.id,
                    body=SIGNED_OUT_NOTIFICATION.format(site=profile.site),
                    path=f"/browsers/profiles/{profile.id}/login",
                )
    message = SIGNED_OUT_SHARED_MESSAGE if conversation else SIGNED_OUT_SHARED_STEP_MESSAGE
    return {"result": message.format(site=profile.site)}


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
    resolves first. Use it to read the page. Do not scroll, click, or type in a script: a
    site can see that no person did it. browser_action does them with the mouse and the
    keyboard. In a chat, the page is the one that browser_navigate opened last. The
    answer's screenshot is a picture for the person. Do not open it."""
    async with browser.pinchtab() as pinchtab:
        answer = {"result": await pinchtab.evaluate(expression)}
        return answer | await browser.record(pinchtab, "Ran a script")


@agent_browser_router.get("/snapshot", operation_id="browser_snapshot", tags=BROWSER_TOOL_TAGS)
async def browser_snapshot(browser: AgentBrowserDep) -> dict:
    """The page's accessibility tree, one line for each element: its ref, its role, its
    name, and its value. The refs name elements for browser_action. In a chat, the page is
    the one that browser_navigate opened last."""
    async with browser.pinchtab() as pinchtab:
        snapshot = await pinchtab.snapshot()
        await browser.keep_names(snapshot)
        await browser.record(pinchtab, "Read the page")
        return {"snapshot": snapshot}


@agent_browser_router.get("/text", operation_id="browser_text", tags=BROWSER_TOOL_TAGS)
async def browser_text(browser: AgentBrowserDep) -> dict:
    """The page's main text. In a chat, the page is the one that browser_navigate
    opened last."""
    async with browser.pinchtab() as pinchtab:
        text = await pinchtab.text()
        await browser.record(pinchtab, "Read the page")
        return {"text": text}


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
    """One PinchTab action on the page, such as click with a ref. To scroll the page, give
    scrollY in pixels: a screen is about 1000. One call can scroll up to 20 screens. It
    stops after each one, so that a page such as a feed loads more. Then read the page
    once. In a chat, the page is the one that browser_navigate opened last. The answer's
    screenshot is a picture for the person. Do not open it."""
    async with browser.pinchtab() as pinchtab:
        answer = await pinchtab.action(kind, **fields)
        return answer | await browser.record(pinchtab, browser.get_action_step(kind, fields))
