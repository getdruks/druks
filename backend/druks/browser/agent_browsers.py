import json
import logging
import re
import secrets
from base64 import b64decode
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import asyncssh
import httpx
from drukbox_sdk.exceptions import SandboxNotFoundError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account, PersonalAccessToken
from druks.browser import constants, exceptions, sessions
from druks.browser.enums import BrowserClient
from druks.browser.models import BrowserEntry, BrowserProfile, BrowserRecording
from druks.browser.pinchtab import PinchTab
from druks.core.models import uuid7_str
from druks.database import session_scope
from druks.durable.engine import autocommit_session
from druks.harnesses.exceptions import HarnessSandboxProvisioningError
from druks.locks import lock
from druks.mcp.constants import BROWSER_SERVER_NAME
from druks.mcp.helpers import get_bearer_token_env_var
from druks.mcp.inbound import get_druks_account_token, get_druks_mcp_server
from druks.models import Base
from druks.redis import get_client
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import McpServer
from druks.sandbox.exceptions import HostGone
from druks.sandbox.models import SecretRef
from druks.secrets.models import VaultSecret
from druks.settings import get_settings

if TYPE_CHECKING:
    from druks.chat.models import Conversation
    from druks.sandbox.host import Host

logger = logging.getLogger(__name__)

# The ref and the name in a line of a snapshot, such as: e3:textbox "Email" val="ana"
SNAPSHOT_NAME = re.compile(r'^(e\d+):\S+ "(.*?)"(?= val="|[^"\n]*$)', re.MULTILINE)


def get_card_message(conversation: "Conversation", *, button: str, action: str) -> str:
    """What the agent does when its reply shows the browser card with ``button``. A
    channel draws no card, so its agent first sends the person to the same chat in the
    web chat."""
    message = constants.CARD_MESSAGE.format(button=button, action=action)
    if not conversation.channel:
        return message
    if endpoint := get_settings().urls.endpoint.rstrip("/"):
        link = f"{endpoint}/chat/{conversation.id}"
        return constants.CHANNEL_LINK_MESSAGE.format(link=link) + message
    return constants.CHANNEL_PLACE_MESSAGE + message


def get_page_host(url: str) -> str:
    """The host of the page at ``url``. Raises when the address is not an http or https
    page."""
    host = urlsplit(url).hostname
    # A browser reads a backslash as a slash, and urlsplit does not, so the two can
    # find different hosts in one address.
    if urlsplit(url).scheme not in ("http", "https") or not host or "\\" in url:
        raise exceptions.BrowserAddressInvalidError(url)
    return host


def _chat_key(conversation_id: str) -> str:
    """The key of the record of the chat's first browser."""
    return f"{constants.AGENT_BROWSER_KEY_PREFIX}chat:{conversation_id}"


def _shared_key(record_key: str) -> str:
    """The key of the record of the shared browser beside the first browser of a chat or
    of a step, which has ``record_key``."""
    return f"{record_key}{constants.SHARED_BROWSER_SUFFIX}"


def _last_key(record_key: str) -> str:
    """The key that holds the key of the browser of the last browser_navigate, of the
    browsers of the chat or of the step whose first browser has ``record_key``."""
    return f"{record_key}:last"


def _get_login(profile: BrowserProfile) -> dict:
    """What a browser that opens each site keeps of the profile of a login that it holds.
    In a chat, a change of Read only closes the browser at the agent's next call. A new
    sign-in to the profile puts the new state in the browser at the next browser_navigate
    to its site."""
    refreshed_at = profile.last_refreshed_at
    return {
        "site": profile.site,
        "is_read_only": profile.is_read_only,
        "refreshed_at": refreshed_at and refreshed_at.isoformat(),
    }


def _get_domains(host: str) -> set[str]:
    """The host and each parent domain of it that has two labels or more."""
    labels = host.lower().split(".")
    return {".".join(labels[index:]) for index in range(len(labels) - 1)}


def _list_logins(profiles: list[BrowserProfile], *, is_own: bool) -> list[BrowserProfile]:
    """The profiles of ``profiles`` whose logins one browser gets: those of the person,
    or else the shared ones. So a browser never holds the logins of two owners."""
    return [profile for profile in profiles if profile.is_shared != is_own]


def _list_screen_recordings(recording: dict) -> list[dict]:
    """The fields of the entry of each screen recording that came with ``recording``. The
    box has a clock of its own, so each time moves to the clock of Druks."""
    clock_difference = datetime.now(UTC) - datetime.fromtimestamp(recording["now"] / 1000, UTC)
    return [
        {
            "id": screen_recording["step"],
            "started_at": datetime.fromtimestamp(screen_recording["startedAt"] / 1000, UTC)
            + clock_difference,
            "screen_recording": b64decode(screen_recording["data"]),
            "screen_recording_duration": screen_recording["duration"],
        }
        for screen_recording in recording["screenRecordings"]
    ]


class AgentBrowser:
    """A browser that an agent drives through the browser tools: the borrowed
    browser of one agent call, a browser of a step of a manifest file, or a browser of
    a chat. Its record in Redis is all that ties the tools to it.

    A browser holds the logins of one owner. So the chat and the step of a person have
    two browsers: the first one has the logins of the person, and it opens each page of
    a site with no profile. The shared browser beside it has the logins of the shared
    profiles. The step of a workflow that no person stands behind has only the first
    one, with the logins of the shared profiles."""

    def __init__(
        self,
        record_key: str,
        host_id: str | None,
        token: str,
        *,
        site: str | None,
        recording_id: str,
        profile_id: str | None = None,
        conversation_id: str | None = None,
        agent_call_id: str | None = None,
        is_headless: bool = False,
        is_read_only: bool = False,
        workflow: str | None = None,
        needed_profile_id: str | None = None,
        logins: dict[str, dict] | None = None,
        login_site: str | None = None,
        names: dict[str, str] | None = None,
    ) -> None:
        self.record_key = record_key
        # The browser of a step has no box before its agent opens the first page.
        self.host_id = host_id
        self.token = token
        # A browser with no site opens each public address, with the logins of one
        # owner: a browser of a chat, and a browser of a step whose session has no site.
        self.site = site
        # The recording gets its row at the first step.
        self.recording_id = recording_id
        self.profile_id = profile_id
        # A chat's browser has the conversation, and an agent call's has the call.
        self.conversation_id = conversation_id
        self.agent_call_id = agent_call_id
        self.is_headless = is_headless
        # With this on, the browser of a step drops each request that is not a GET, to
        # each site.
        self.is_read_only = is_read_only
        # For the browser of a step, the kind of its workflow when a person stands behind it.
        self.workflow = workflow
        # The profile that the agent of a step needs from its person before the step can
        # run again: an Allow, or a sign-in.
        self.needed_profile_id = needed_profile_id
        # The logins that a browser with no site holds, by the id of their profile. Each
        # is what ``_get_login`` gave when the login went in, with ``loaded_at``, the time
        # when the browser read its state, and ``is_signed_out``, which the agent of a
        # step sets when it finds a shared login signed out.
        self.logins = logins or {}
        # In a browser with no site, the site of the login for the page that
        # browser_navigate opened last. None when the browser holds no login for that page.
        self.login_site = login_site
        # The names of the page's elements by ref, from the last browser_snapshot.
        self.names = names or {}

    @classmethod
    @asynccontextmanager
    async def lend(
        cls,
        session: sessions.BrowserSession,
        client: BrowserClient,
        *,
        account_id: str | None,
        workflow: str | None = None,
        call_id: str,
    ):
        """Borrow ``session`` for the call under a key that allows the browser
        tools. Yields the server and the secret that the call's box gets. After
        the block, the key is revoked and the browser is released. ``workflow`` is
        the kind of a workflow with a person behind it: its agent needs the Allow of
        that person for a profile of that person. The session of an instruction of a
        manifest file has no site. Its browser starts at the first
        browser_navigate, and its key also allows browser_sign_in. After the block,
        Druks saves the logins of each browser of the step, and raises when the agent
        asked its person for a profile."""
        is_multi_site = session.is_multi_site
        tools = constants.BROWSER_TOOLS
        if is_multi_site:
            tools = (*tools, constants.SIGN_IN_TOOL)
        variable = get_bearer_token_env_var(BROWSER_SERVER_NAME)
        server = McpServer(
            name=BROWSER_SERVER_NAME,
            url=get_druks_mcp_server(allowed_tools=tools).url,
            bearer_token_env_var=variable,
        )
        # The key is committed on its own: the box's entry issues from the row
        # whatever the agent step's transaction does, and so does the revoke.
        async with session_scope() as db:
            account = await Account.get_for_run(db, account_id)
            key = await get_druks_account_token(
                db, account.id, tools, name=f"{BROWSER_SERVER_NAME} {call_id}"
            )
            key_id, key_prefix = key.id, key.identity["token_prefix"]
        secret = SecretRef(
            name=variable.lower(), secret_id=key_id, host=urlsplit(server.url).hostname
        )
        record_key = f"{constants.AGENT_BROWSER_KEY_PREFIX}{key_prefix}"
        # The call that a stopped process left has its record still, and its browser runs.
        browser = await cls._load(record_key) or cls(
            record_key,
            None,
            secrets.token_urlsafe(32),
            site=session.site,
            recording_id=uuid7_str(),
            agent_call_id=call_id,
            is_headless=session.headless,
            is_read_only=is_multi_site and session.read_only,
            workflow=workflow,
        )
        try:
            async with AsyncExitStack() as stack:
                if not is_multi_site:
                    # A call in a workflow body has no session. The borrow reads and
                    # writes the profile as app code in a @step does, so it gets the
                    # session of a step.
                    await stack.enter_async_context(autocommit_session())
                    box, profile = await stack.enter_async_context(
                        session._borrow(
                            client=client, token=browser.token, is_recorded=True, workflow=workflow
                        )
                    )
                    browser.host_id = box.id
                    browser.profile_id = profile and profile.id
                await browser.save(SANDBOX_HOST_LEASE_SECONDS)
                try:
                    yield server, secret
                finally:
                    # A tool call that runs now ends first.
                    async with lock(f"lock:{record_key}"):
                        if is_multi_site:
                            needed_profile_id = await cls._close_for_step(record_key, browser)
                        else:
                            needed_profile_id = None
                            await get_client().delete(record_key)
                            await browser._finish_recording(box)
                if needed_profile_id:
                    # A step cannot wait for a person. The workflow waits, and then the
                    # step runs again.
                    async with session_scope() as db:
                        profile = await db.get(BrowserProfile, needed_profile_id)
                        raise exceptions.BrowserProfileNeededError(
                            profile.id, profile.site, is_ready=profile.is_ready
                        )
        finally:
            async with session_scope() as db:
                await (await PersonalAccessToken.get_for_prefix(db, key_prefix)).revoke()
                await (await VaultSecret.reload(db, key_id)).revoke("agent call ended")

    @classmethod
    async def _load(cls, record_key: str, seconds: int | None = None) -> "AgentBrowser | None":
        """The browser of the record. With ``seconds``, the record lasts that long again."""
        if record := await get_client().getex(record_key, ex=seconds):
            return cls(record_key, **json.loads(record))

    @classmethod
    async def _close_for_step(cls, record_key: str, browser: "AgentBrowser") -> str | None:
        """Close each browser of the step whose first browser is ``browser``. Returns the
        profile that the agent asked its person for, when it asked."""
        # The tools wrote the box and the logins to the record.
        browsers = [await cls._load(record_key) or browser]
        if shared := await cls._load(_shared_key(record_key)):
            browsers.append(shared)
        await get_client().delete(_last_key(record_key))
        needed_profile_id = None
        for open_browser in browsers:
            await open_browser.close()
            needed_profile_id = needed_profile_id or open_browser.needed_profile_id
        return needed_profile_id

    @classmethod
    async def get_for_key(cls, key_prefix: str) -> "AgentBrowser":
        """The first browser of the key's call. It has the settings of the call. Raises
        once the call has ended."""
        if browser := await cls._load(f"{constants.AGENT_BROWSER_KEY_PREFIX}{key_prefix}"):
            return browser
        raise exceptions.AgentBrowserGoneError

    async def get_last(self) -> "AgentBrowser":
        """Of the browsers of the step whose first browser this is, the one of the last
        browser_navigate: this one, or the shared browser beside it."""
        last_key = await get_client().get(_last_key(self.record_key))
        if last_key:
            return await self._load(last_key.decode()) or self
        return self

    @classmethod
    async def get_for_chat(
        cls, session: AsyncSession, conversation: "Conversation"
    ) -> "AgentBrowser":
        """The open browser of the chat's last browser_navigate."""
        profiles = await BrowserProfile.list_usable(
            session, account=conversation.account, conversation=conversation
        )
        last_key = await get_client().getex(
            _last_key(_chat_key(conversation.id)), ex=constants.CHAT_BROWSER_IDLE_SECONDS
        )
        if last_key and (browser := await cls._load_in_chat(last_key.decode(), profiles)):
            return browser
        raise exceptions.AgentBrowserGoneError

    @classmethod
    async def navigate_in_chat(
        cls, session: AsyncSession, *, conversation: "Conversation", url: str
    ) -> tuple["AgentBrowser", BrowserProfile | None]:
        """The chat's browser for the page at ``url``, and the profile that the person who
        asks has for the site of the page. The page of a site whose profile is the shared
        one opens in the chat's shared browser. Each other page opens in the chat's first
        browser. Each of the two opens each public address. It starts here, with the
        login of each Ready profile of its owner that the person allowed in this chat. A
        login that the person allowed after the start, or signed in to again, goes into
        the open browser here, and its open pages and its other logins stay. Raises when
        the person has a Ready profile for the site and has not allowed the agent on it
        in this chat. The answer names the card of the reply. A page of a site with no
        profile, or with one that is not Ready, needs no permission."""
        host = get_page_host(url)
        profiles = await BrowserProfile.list_usable(
            session, account=conversation.account, conversation=conversation
        )
        profile = await BrowserProfile.lookup(session, account=conversation.account, host=host)
        login = profile if profile and profile.is_ready else None
        if login and login not in profiles:
            ending = get_card_message(conversation, button="Allow", action="allows it")
            raise exceptions.BrowserNotAllowedError(login.site, ending)
        first_key = _chat_key(conversation.id)
        is_shared = bool(profile and profile.is_shared)
        record_key = first_key
        if is_shared:
            record_key = _shared_key(first_key)
        logins = _list_logins(profiles, is_own=not is_shared)
        # A harness can call the tool twice at once: the second call waits for the
        # start, and gets the browser of the first. The add of a login opens a tab of its
        # own for a moment, so no tool uses the browser at that time.
        async with lock(f"lock:{record_key}"):
            browser = await cls._load_in_chat(record_key, logins)
            if not browser:
                browser = cls(
                    record_key,
                    None,
                    secrets.token_urlsafe(32),
                    site=None,
                    recording_id=uuid7_str(),
                    conversation_id=conversation.id,
                )
            await browser.open(logins, login)
            await browser.save(constants.CHAT_BROWSER_IDLE_SECONDS)
        return browser, profile

    async def navigate_in_step(
        self, session: AsyncSession, *, account: Account | None, profile: BrowserProfile | None
    ) -> "AgentBrowser":
        """The browser of the step for a page whose site has ``profile``, or has none.
        This is the first browser of the step. ``account`` is the person of the workflow,
        and a workflow that no person stands behind has none: only the workflow of a person
        gets a login of a person. In the workflow of a person, the page of a site whose profile
        is the shared one opens in the shared browser beside this one, which gets the
        settings of this one. The browser starts here, with the login of each Ready
        profile that the workflow can use and that its owner has. Raises
        ``BrowserProfileNeededError`` when ``profile`` is Ready and its person has not
        allowed the workflow on it. The caller then asks for the profile with
        ``request_profile``. The request holds the lock of the record of this browser."""
        profiles = await BrowserProfile.list_usable(
            session, account=account, workflow=self.workflow
        )
        login = profile if profile and profile.is_ready else None
        if login and login not in profiles:
            raise exceptions.BrowserProfileNeededError(login.id, login.site, is_ready=True)
        # Only the workflow of a person has a shared browser beside its first one.
        is_shared = bool(account and profile and profile.is_shared)
        browser = self
        if is_shared:
            record_key = _shared_key(self.record_key)
            browser = await self._load(record_key) or AgentBrowser(
                record_key,
                None,
                secrets.token_urlsafe(32),
                site=None,
                recording_id=uuid7_str(),
                agent_call_id=self.agent_call_id,
                is_headless=self.is_headless,
                is_read_only=self.is_read_only,
                workflow=self.workflow,
            )
        # In the workflow of a person, the first browser has the logins of that person.
        logins = _list_logins(profiles, is_own=bool(account) and not is_shared)
        await browser.open(logins, login)
        # The record of the shared browser is new at its first page.
        await browser.save(SANDBOX_HOST_LEASE_SECONDS)
        return browser

    async def keep_as_last(self) -> None:
        """Note that browser_navigate opened its last page in this browser. The other
        browser tools then act on this one, of the browsers of its chat or of its step."""
        seconds = SANDBOX_HOST_LEASE_SECONDS
        if self.conversation_id:
            seconds = constants.CHAT_BROWSER_IDLE_SECONDS
        first_key = self.record_key.removesuffix(constants.SHARED_BROWSER_SUFFIX)
        await get_client().set(_last_key(first_key), self.record_key, ex=seconds)

    @classmethod
    async def _load_in_chat(
        cls, record_key: str, profiles: list[BrowserProfile]
    ) -> "AgentBrowser | None":
        """The chat's open browser, with its life renewed. ``profiles`` are the profiles
        that the agent can use in the chat now. The agent must still have each
        login that the browser holds: after a change of Read only, or when a permission
        is gone, the browser closes here. A browser whose box is gone closes here too."""
        browser = await cls._load(record_key, constants.CHAT_BROWSER_IDLE_SECONDS)
        if not browser:
            return
        usable = {profile.id: profile for profile in profiles}
        for profile_id, login in browser.logins.items():
            profile = usable.get(profile_id)
            if not profile or profile.is_read_only != login["is_read_only"]:
                await browser.close()
                return
        expires_at = datetime.now(UTC) + timedelta(seconds=constants.CHAT_BROWSER_LEASE_SECONDS)
        try:
            await sandbox_client.set_expiry(host_id=browser.host_id, expires_at=expires_at)
        except SandboxNotFoundError:
            await browser.close()
            return
        return browser

    async def open(self, profiles: list[BrowserProfile], login: BrowserProfile | None) -> None:
        """Make the browser ready for a page whose site has ``login``, or has none. A
        browser with no box starts here, with the login of each Ready profile of
        ``profiles``, which have one owner. No block holds the box, because each tool
        call is its own request.
        A login that the person allowed after the start, or signed in to again, goes
        into the open browser here, and its open pages and its other logins stay. The
        caller holds the lock of the record: the add of a login opens a tab of its own
        for a moment, so no tool uses the browser at that time. The caller saves the
        record."""
        new_logins = []
        # Before the browser reads the state, so that its save leaves each sign-in that
        # lands from now on.
        loaded_at = Base.utc_now().isoformat()
        if self.host_id and login and not self.holds(login):
            try:
                async with sandbox_client.attach(host_id=self.host_id) as box:
                    await sessions.add_login(box, login)
            except (exceptions.BrowserLaunchError, asyncssh.Error, OSError, HostGone) as error:
                # In a step, the tool answers with the error.
                if not self.conversation_id:
                    raise
                # A browser of a chat that cannot take the login is dead. The new one
                # starts with the login.
                logger.warning(
                    "the browser in sandbox host %s took no login: %r", self.host_id, error
                )
                await self.close()
                self.host_id = None
                self.recording_id = uuid7_str()
                self.names = {}
            else:
                new_logins = [login]
        if not self.host_id:
            new_logins = [profile for profile in profiles if profile.is_ready]
            env, proxy = sessions.get_launch_options(
                constants.EACH_HOST,
                client=BrowserClient.PINCHTAB,
                token=self.token,
                read_only=self.is_read_only,
                is_recorded=True,
            )
            # The browser holds more than one login, so Read only holds for each login by
            # itself: the launcher drops only the requests to the domains of these logins.
            env["DRUKS_BROWSER_READ_ONLY_SITES"] = json.dumps(
                [profile.site for profile in new_logins if profile.is_read_only]
            )
            lease_seconds = SANDBOX_HOST_LEASE_SECONDS
            if self.conversation_id:
                lease_seconds = constants.CHAT_BROWSER_LEASE_SECONDS
            self.host_id = await sessions.open_browser(
                None,
                new_logins,
                env=env,
                proxy=proxy,
                headless=self.is_headless,
                lease_seconds=lease_seconds,
            )
            self.logins = {}
        for profile in new_logins:
            self.logins[profile.id] = _get_login(profile) | {
                "loaded_at": loaded_at,
                "is_signed_out": False,
            }
            await profile.mark_used()
            # Only the person of a profile sees the recording of a step that used it.
            if self.agent_call_id and not profile.is_shared:
                self.profile_id = profile.id
        self.login_site = login and login.site

    async def request_profile(self, profile: BrowserProfile) -> dict[str, str]:
        """Note that the agent of a step needs ``profile`` from its person, and return the
        answer of the tool. A tool call cannot wait for a person. The workflow asks
        when the step ends: for an Allow when the profile is Ready, else for a sign-in."""
        self.needed_profile_id = profile.id
        await self.save()
        action = "allow the workflow to use the profile for" if profile.is_ready else "sign in to"
        return {
            "result": f"End your turn. Druks will ask the person to {action} {profile.site}. "
            "The step will start again after the answer."
        }

    def holds(self, profile: BrowserProfile) -> bool:
        """Whether the browser holds the login of the profile, with the state that the
        profile has now."""
        login = self.logins.get(profile.id)
        return bool(login) and _get_login(profile).items() <= login.items()

    def get_read_only_neighbor(self, host: str) -> str | None:
        """The site of a read-only login of the browser that has a domain in common with
        ``host``. A cookie of that domain makes the browser drop the requests to
        ``host`` too."""
        for login in self.logins.values():
            if login["is_read_only"] and _get_domains(host) & _get_domains(login["site"]):
                return login["site"]

    async def close(self) -> None:
        """Release the box of the browser and drop its record. The browser of a step
        first saves the state of each login that it holds back to its profile, but not
        to a profile with Read only on. Each profile keeps only the part of the state
        that its site uses, so the browser saves nothing to another owner and nothing
        of a site that it has no login for. No lock holds a profile while the
        browser reads its state: when two steps end at the same time, the later one
        wins for a site that both saved. A sign-in that lands while the step works
        stays: the save replaces nothing that it wrote. A login that Druks cannot
        save keeps the state of its profile, because the agent has finished its work.
        The state of the browser of a chat is never saved back.
        The browser of a step also brings back its last screen recordings."""
        await get_client().delete(self.record_key)
        if not self.host_id:
            return
        saved_logins = {
            profile_id: login
            for profile_id, login in self.logins.items()
            if not login["is_read_only"] and not login["is_signed_out"]
        }
        try:
            if not self.conversation_id:
                async with sandbox_client.attach(host_id=self.host_id) as box:
                    await self._finish_recording(box)
                    if saved_logins:
                        state = await sessions.export_state(box, None)
                for profile_id, login in saved_logins.items():
                    # Each login has a session of its own, so the save of one login
                    # commits before the next one starts.
                    async with session_scope() as session:
                        profile = await session.get(BrowserProfile, profile_id)
                        # A profile that another step found signed out keeps that
                        # status. A profile that the person signed in to again keeps
                        # the new state.
                        if profile.is_ready and not profile.is_read_only and self.holds(profile):
                            loaded_at = datetime.fromisoformat(login["loaded_at"])
                            await profile.update_login(state, loaded_at=loaded_at)
        # The sandbox service and the host raise a RuntimeError when the box has no
        # address or the service refuses the request.
        except (
            exceptions.BrowserExportError,
            HarnessSandboxProvisioningError,
            HostGone,
            RuntimeError,
            SQLAlchemyError,
            asyncssh.Error,
            OSError,
        ) as error:
            logger.warning(
                "Druks saved no login of the browser in sandbox host %s: %r", self.host_id, error
            )
        finally:
            await sandbox_client.release(host_id=self.host_id)

    async def save(self, seconds: int | None = None) -> None:
        """Write the record, which lasts ``seconds``. Without them, a record that is still
        there keeps its time."""
        record = {
            "host_id": self.host_id,
            "token": self.token,
            "site": self.site,
            "recording_id": self.recording_id,
            "profile_id": self.profile_id,
            "conversation_id": self.conversation_id,
            "agent_call_id": self.agent_call_id,
            "is_headless": self.is_headless,
            "is_read_only": self.is_read_only,
            "workflow": self.workflow,
            "needed_profile_id": self.needed_profile_id,
            "logins": self.logins,
            "login_site": self.login_site,
            "names": self.names,
        }
        await get_client().set(
            self.record_key,
            json.dumps(record),
            ex=seconds,
            xx=not seconds,
            keepttl=not seconds,
        )

    @asynccontextmanager
    async def pinchtab(self):
        """The bridge in the browser's box. One tool at a time: a harness can call two at
        once, and both would open a tab. The request of a key of an agent call holds the
        lock of its record already. When Chrome or its box dies, a chat's
        browser closes, and the next browser_navigate starts a new one."""
        record_lock = nullcontext()
        if self.conversation_id:
            record_lock = lock(f"lock:{self.record_key}")
        try:
            async with (
                record_lock,
                sandbox_client.attach(host_id=self.host_id) as browser,
                PinchTab.connect(browser, self.token) as pinchtab,
            ):
                yield pinchtab
        except (
            httpx.NetworkError,
            httpx.RemoteProtocolError,
            asyncssh.Error,
            OSError,
            HostGone,
        ) as error:
            # The box of an agent call stays: Druks stores the profile from it after the
            # call.
            if self.conversation_id:
                logger.warning("the browser in sandbox host %s died: %r", self.host_id, error)
                await self.close()
                raise exceptions.AgentBrowserGoneError from error
            raise

    async def record(self, pinchtab: PinchTab, step: str) -> dict[str, str]:
        """Record a step that the browser did, with the screen recordings that ended since
        the step before. In a workflow, the one of this step comes with a later step or at
        the close, so the agent does not wait for it. The browser of a chat can expire
        without a close, so its step waits. Returns what the recording adds to the tool's
        answer. A failure here never fails the tool."""
        fields: dict[str, object] = {
            "id": uuid7_str(),
            "started_at": datetime.now(UTC),
            "step": step,
        }
        screen_recordings = []
        try:
            response = await pinchtab.http.get(
                "/recording",
                params={"step": fields["id"], "isComplete": bool(self.conversation_id)},
                timeout=constants.RECORDER_TIMEOUT_SECONDS,
            )
            recording = response.raise_for_status().json()
            screen_recordings = _list_screen_recordings(recording)
            fields["click"] = recording["click"]
            if url := recording["url"]:
                # An address can hold a secret in its query or its fragment.
                page = urlsplit(url)
                if page.hostname:
                    fields["address"] = f"{page.hostname}{page.path}"
                # PinchTab waits 30 seconds for a screenshot of a tab that closed, which has no
                # address.
                if recording["isStep"]:
                    # A screenshot with a scale shrinks the page on the screen for a moment.
                    response = await pinchtab.http.get(
                        "/screenshot", params={"raw": "true", "quality": 30}
                    )
                    fields["screenshot"] = response.raise_for_status().content
        except httpx.HTTPError as error:
            logger.warning("the recorder in sandbox host %s failed: %r", self.host_id, error)
        try:
            # The step commits before the next tool starts: both write the same recording.
            async with session_scope() as session:
                entry = await BrowserRecording.add_step(
                    session, self, screen_recordings=screen_recordings, **fields
                )
                return {"screenshot": entry.screenshot.url} if entry.screenshot else {}
        except (OSError, SQLAlchemyError) as error:
            logger.warning("recording %s lost a step: %r", self.recording_id, error)
            return {}

    async def _finish_recording(self, box: "Host") -> None:
        """Save the screen recordings that the box still has."""
        try:
            async with PinchTab.connect(box, self.token) as pinchtab:
                response = await pinchtab.http.get(
                    "/recording",
                    params={"isComplete": True},
                    timeout=constants.RECORDER_TIMEOUT_SECONDS,
                )
            screen_recordings = _list_screen_recordings(response.raise_for_status().json())
            async with session_scope() as session:
                for fields in screen_recordings:
                    await BrowserEntry.save(session, self.recording_id, **fields)
        except (httpx.HTTPError, asyncssh.Error, OSError, SQLAlchemyError) as error:
            logger.warning("recording %s lost its end: %r", self.recording_id, error)

    async def keep_names(self, snapshot: str) -> None:
        """Keep the names of a snapshot's elements for the words of the next actions. The
        caller holds the lock of the record."""
        # In a chat, a browser_navigate can write a login to the record after this call
        # read it. Only the names change here.
        browser = await self._load(self.record_key) or self
        browser.names = {
            ref: " ".join(name.split())[: constants.ELEMENT_NAME_MAX_LENGTH]
            for ref, name in SNAPSHOT_NAME.findall(snapshot)
        }
        await browser.save()

    def get_action_step(self, kind: str, fields: dict) -> str:
        """The words of an action. They never hold a value that the agent typed or chose,
        because it can be a secret."""
        name = self.names.get(fields.get("ref", ""), "")
        match kind:
            case "click":
                return f"Clicked {name}".strip()
            case "type" | "fill":
                return f"Typed in {name}" if name else "Typed"
            case "select":
                return f"Selected in {name}" if name else "Selected"
            case "hover":
                return f"Pointed at {name}" if name else "Pointed at the page"
            case "press" if fields.get("key") in constants.NAMED_KEYS:
                return f"Pressed {fields['key']}"
            case "press":
                return "Pressed a key"
            case "scroll":
                return "Scrolled"
        return "Used the page"

    @classmethod
    async def list_open(cls, recordings: list[BrowserRecording]) -> dict[str, "AgentBrowser"]:
        """The open browsers behind the recordings, by the id of the recording that each one
        makes now. A read does not renew the life of a browser."""
        if not recordings:
            return {}
        records = await get_client().mget([recording.browser_key for recording in recordings])
        browsers = [
            cls(recording.browser_key, **json.loads(record))
            for recording, record in zip(recordings, records, strict=True)
            if record
        ]
        return {browser.recording_id: browser for browser in browsers}
