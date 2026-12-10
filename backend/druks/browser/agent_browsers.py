import json
import secrets
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlencode, urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account, PersonalAccessToken
from druks.browser import exceptions, sessions
from druks.browser.constants import AGENT_BROWSER_KEY_PREFIX, BROWSER_TOOLS
from druks.browser.enums import BrowserClient, BrowserSessionStatus
from druks.browser.models import BrowserPermission, StoredBrowserSession
from druks.browser.pinchtab import PinchTab
from druks.chat.enums import MessageState
from druks.chat.models import Message
from druks.database import session_scope
from druks.locks import lock
from druks.mcp.constants import BROWSER_SERVER_NAME
from druks.mcp.helpers import get_bearer_token_env_var
from druks.mcp.inbound import get_druks_account_token, get_druks_mcp_server
from druks.redis import get_client
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import McpServer
from druks.sandbox.models import SecretRef
from druks.sandbox.templates import get_template_id
from druks.secrets.models import VaultSecret
from druks.settings import get_settings

if TYPE_CHECKING:
    from druks.chat.models import Conversation


def get_permission_link(site: str, agent_id: str | None) -> str:
    """Where the person allows an agent on their login for ``site``, or signs in."""
    endpoint = get_settings().urls.endpoint.rstrip("/")
    if not endpoint:
        return "Settings → Connections → Browser"
    query = {"tab": "browser", "site": site, **({"agent": agent_id} if agent_id else {})}
    return f"{endpoint}/settings/connections?{urlencode(query)}"


def _turn_key(conversation_id: str, message_id: str) -> str:
    return f"{AGENT_BROWSER_KEY_PREFIX}chat:{conversation_id}:{message_id}"


def _turn_lock(conversation_id: str) -> str:
    return f"lock:{AGENT_BROWSER_KEY_PREFIX}chat:{conversation_id}"


def _site_key(conversation_id: str, message_id: str, site: str) -> str:
    return f"{_turn_key(conversation_id, message_id)}:site:{site}"


class AgentBrowser:
    """A browser that an agent drives through the browser tools: the borrowed
    browser of one agent call, or a browser of one site in a Chat turn. Its
    record in Redis is all that ties the tools to it."""

    def __init__(
        self, record_key: str, host_id: str, token: str, tab_id: str = "", profile_id: str = ""
    ) -> None:
        self.record_key = record_key
        self.host_id = host_id
        self.token = token
        self.tab_id = tab_id
        self.profile_id = profile_id

    @classmethod
    @asynccontextmanager
    async def lend(
        cls,
        session: sessions.BrowserSession,
        client: BrowserClient,
        *,
        account_id: str | None,
        call_id: str,
    ):
        """Borrow ``session`` for the call under a key that allows the browser
        tools. Yields the server and the secret that the call's box gets. After
        the block, the key is revoked and the browser is released."""
        variable = get_bearer_token_env_var(BROWSER_SERVER_NAME)
        server = McpServer(
            name=BROWSER_SERVER_NAME,
            url=get_druks_mcp_server(allowed_tools=BROWSER_TOOLS).url,
            bearer_token_env_var=variable,
        )
        # The key is committed on its own: the box's entry issues from the row
        # whatever the agent step's transaction does, and so does the revoke.
        async with session_scope() as db:
            account = await Account.get_for_run(db, account_id)
            key = await get_druks_account_token(
                db, account.id, BROWSER_TOOLS, name=f"{BROWSER_SERVER_NAME} {call_id}"
            )
            key_id, key_prefix = key.id, key.identity["token_prefix"]
        secret = SecretRef(
            name=variable.lower(), secret_id=key_id, host=urlsplit(server.url).hostname
        )
        token = secrets.token_urlsafe(32)
        try:
            async with session._borrow(client=client, token=token) as browser:
                lent = cls(f"{AGENT_BROWSER_KEY_PREFIX}{key_prefix}", browser.id, token)
                await lent.save()
                try:
                    yield server, secret
                finally:
                    await get_client().delete(lent.record_key)
        finally:
            async with session_scope() as db:
                await (await PersonalAccessToken.get_for_prefix(db, key_prefix)).revoke()
                await (await VaultSecret.reload(db, key_id)).revoke("agent call ended")

    @classmethod
    async def _load(cls, record_key: str) -> "AgentBrowser | None":
        if record := await get_client().get(record_key):
            return cls(record_key, **json.loads(record))
        return None

    @classmethod
    async def get_for_key(cls, key_prefix: str) -> "AgentBrowser":
        """The browser that the key drives. Raises once its call has ended."""
        if browser := await cls._load(f"{AGENT_BROWSER_KEY_PREFIX}{key_prefix}"):
            return browser
        raise exceptions.AgentBrowserGoneError

    @classmethod
    async def get_for_turn(cls, conversation_id: str, message_id: str) -> "AgentBrowser":
        """The browser of the turn's last browser_navigate."""
        redis = get_client()
        site = await redis.get(f"{_turn_key(conversation_id, message_id)}:last")
        if site and (
            browser := await cls._load(_site_key(conversation_id, message_id, site.decode()))
        ):
            return browser
        raise exceptions.TurnBrowserMissingError

    @classmethod
    async def get_login(
        cls, session: AsyncSession, conversation: "Conversation", host: str
    ) -> StoredBrowserSession:
        """The Ready profile whose login the agent of the conversation uses for ``host``:
        the person's own profile first, else the shared one. Raises when no login is
        Ready, or when the person has not allowed the agent on it. In a chat with cards,
        the answer names the card, elsewhere the link."""
        profile = await StoredBrowserSession.lookup(
            session, account_id=conversation.account_id, host=host
        )
        site = profile.site if profile else host.removeprefix("www.")
        link = None if conversation.has_cards else get_permission_link(site, conversation.agent_id)
        if not profile or profile.status != BrowserSessionStatus.READY.value:
            raise exceptions.BrowserLoginNotReadyError(site, profile and profile.status, link)
        if not await BrowserPermission.exists(
            session,
            account=conversation.account,
            profile_id=profile.id,
            agent_id=conversation.agent_id,
        ):
            raise exceptions.BrowserNotAllowedError(site, link)
        return profile

    @classmethod
    async def navigate_in_turn(
        cls, session: AsyncSession, *, conversation: "Conversation", message: Message, url: str
    ) -> "AgentBrowser":
        """The turn's browser for the page at ``url``, opened with the login of the
        person who asks when the turn has none for its site yet. Makes it the browser
        of the turn's next tools."""
        host = urlsplit(url).hostname
        if urlsplit(url).scheme not in ("http", "https") or not host:
            raise exceptions.BrowserAddressInvalidError(url)
        browser, site = await cls._find_in_turn(conversation.id, message.id, host)
        if not browser:
            profile = await cls.get_login(session, conversation, host)
            site = profile.site
            browser = await cls._open_in_turn(session, conversation, message.id, profile)
        await get_client().set(
            f"{_turn_key(conversation.id, message.id)}:last", site, ex=SANDBOX_HOST_LEASE_SECONDS
        )
        return browser

    @classmethod
    async def _find_in_turn(
        cls, conversation_id: str, message_id: str, host: str
    ) -> "tuple[AgentBrowser | None, str]":
        """The turn's browser whose site is ``host`` or a parent domain of it, with
        that site. A browser opens only its site and the subdomains of it."""
        sites = await get_client().smembers(f"{_turn_key(conversation_id, message_id)}:sites")
        for site in sorted((site.decode() for site in sites), key=len, reverse=True):
            if host == site or host.endswith(f".{site}"):
                return await cls._load(_site_key(conversation_id, message_id, site)), site
        return None, ""

    @classmethod
    async def _open_in_turn(
        cls,
        session: AsyncSession,
        conversation: "Conversation",
        message_id: str,
        profile: StoredBrowserSession,
    ) -> "AgentBrowser":
        """Start a browser for the profile's site in the turn, as the sign-in window
        starts its browser: no block holds it, because each tool call is its own
        request. Its state is never saved back to the profile."""
        token = secrets.token_urlsafe(32)
        env, proxy = sessions.get_launch_options(
            profile.site, client=BrowserClient.PINCHTAB, token=token, read_only=profile.is_read_only
        )
        try:
            # A tool call is not a run, so it does not wait for a template build.
            template = await get_template_id(sessions.BrowserSession.sandbox, wait=False)
            host = await sandbox_client.provision(
                provider=sessions.BrowserSession.sandbox.provider,
                template=template,
                egress="public",
            )
        except Exception as error:
            raise exceptions.BrowserLaunchError(profile.site, str(error)) from error
        try:
            await sessions.seed_state(host, profile)
            await sessions.launch(host, profile.site, headless=True, env=env, proxy=proxy)
        except BaseException:
            await sandbox_client.release(host_id=host.id)
            raise
        finally:
            await host.aclose()
        site_key = _site_key(conversation.id, message_id, profile.site)
        # The release at the turn end takes this lock after it ends the turn. So under
        # the lock, either the turn still runs and its end closes this browser, or the
        # turn has ended and this browser closes now.
        async with lock(_turn_lock(conversation.id)):
            # Read the row, not the Message this session loaded at the call's start: a
            # turn sent back to pending keeps its loaded state in the identity map.
            state = await session.scalar(select(Message.state).where(Message.id == message_id))
            is_running = state == MessageState.DELIVERED
            # Another call of the turn may have opened this site's browser meanwhile.
            current = await cls._load(site_key)
            if not is_running or current:
                await sandbox_client.release(host_id=host.id)
                if not is_running:
                    raise exceptions.BrowserOutsideTurnError
                return current
            browser = cls(site_key, host.id, token, profile_id=profile.id)
            await browser.save()
            redis = get_client()
            sites_key = f"{_turn_key(conversation.id, message_id)}:sites"
            await redis.sadd(sites_key, profile.site)
            await redis.expire(sites_key, SANDBOX_HOST_LEASE_SECONDS)
        await profile.mark_used()
        return browser

    @classmethod
    async def close_in_turn(cls, conversation_id: str, message_id: str, site: str) -> None:
        """Close the turn's browser of ``site``. A second call does nothing."""
        redis = get_client()
        turn_key = _turn_key(conversation_id, message_id)
        if browser := await cls._load(_site_key(conversation_id, message_id, site)):
            await sandbox_client.release(host_id=browser.host_id)
        await redis.delete(_site_key(conversation_id, message_id, site))
        await redis.srem(f"{turn_key}:sites", site)
        if await redis.get(f"{turn_key}:last") == site.encode():
            await redis.delete(f"{turn_key}:last")

    @classmethod
    async def close_for_messages(cls, conversation_id: str, messages: list[Message]) -> None:
        """Close every browser of the turns of ``messages``, which left the delivered
        state. A second call does nothing, so a replayed step is safe."""
        redis = get_client()
        async with lock(_turn_lock(conversation_id)):
            for message in messages:
                turn_key = _turn_key(conversation_id, message.id)
                for site in await redis.smembers(f"{turn_key}:sites"):
                    await cls.close_in_turn(conversation_id, message.id, site.decode())

    @property
    def record(self) -> str:
        return json.dumps(
            {
                "host_id": self.host_id,
                "token": self.token,
                "tab_id": self.tab_id,
                "profile_id": self.profile_id,
            }
        )

    async def save(self) -> None:
        await get_client().set(self.record_key, self.record, ex=SANDBOX_HOST_LEASE_SECONDS)

    @asynccontextmanager
    async def pinchtab(self):
        """The bridge in the browser's box, on the call's tab. One tool at a
        time: a harness can call two at once, and both would open a tab."""
        async with (
            lock(f"lock:{self.record_key}"),
            sandbox_client.attach(host_id=self.host_id) as browser,
            PinchTab.connect(browser, self.token) as pinchtab,
        ):
            # The tab the last tool left, read under the lock.
            current = await self._load(self.record_key)
            if not current:
                raise exceptions.AgentBrowserGoneError
            self.tab_id = current.tab_id
            pinchtab.tab_id = self.tab_id
            yield pinchtab
            if pinchtab.tab_id != self.tab_id:
                self.tab_id = pinchtab.tab_id
                # Only while the call is open: a late tool must not revive the record.
                await get_client().set(self.record_key, self.record, xx=True, keepttl=True)
