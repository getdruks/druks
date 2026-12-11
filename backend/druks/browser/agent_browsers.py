import json
import secrets
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlencode, urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account, PersonalAccessToken
from druks.browser import constants, exceptions, sessions
from druks.browser.enums import BrowserClient, BrowserLoginAnswer, BrowserSessionStatus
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
from druks.secrets.models import VaultSecret
from druks.settings import get_settings

if TYPE_CHECKING:
    from druks.chat.models import Conversation


def get_settings_message(site: str, agent_id: str | None, *, purpose: str, action: str) -> str:
    """What the agent of a chat with no card tells the person, who then allows the
    agent on their login for ``site`` or signs in, in Settings."""
    endpoint = get_settings().urls.endpoint.rstrip("/")
    if endpoint:
        query = {"tab": "browser", "site": site}
        if agent_id:
            query["agent"] = agent_id
        link = f"{endpoint}/settings/connections?{urlencode(query)}"
        return constants.SETTINGS_LINK_MESSAGE.format(purpose=purpose, link=link, action=action)
    return constants.SETTINGS_PLACE_MESSAGE.format(purpose=purpose, action=action)


def _turn_key(conversation_id: str, message_id: str) -> str:
    return f"{constants.AGENT_BROWSER_KEY_PREFIX}chat:{conversation_id}:{message_id}"


def _turn_lock(conversation_id: str) -> str:
    return f"lock:{constants.AGENT_BROWSER_KEY_PREFIX}chat:{conversation_id}"


def _site_key(conversation_id: str, message_id: str, site: str) -> str:
    return f"{_turn_key(conversation_id, message_id)}:site:{site}"


class AgentBrowser:
    """A browser that an agent drives through the browser tools: the borrowed
    browser of one agent call, or a browser of one site in a Chat turn. Its
    record in Redis is all that ties the tools to it."""

    def __init__(
        self,
        record_key: str,
        host_id: str,
        token: str,
        tab_id: str = "",
        profile_id: str = "",
        is_read_only: bool = False,
    ) -> None:
        self.record_key = record_key
        self.host_id = host_id
        self.token = token
        self.tab_id = tab_id
        self.profile_id = profile_id
        # How this browser started. A change of the profile's switch reaches the next one.
        self.is_read_only = is_read_only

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
            url=get_druks_mcp_server(allowed_tools=constants.BROWSER_TOOLS).url,
            bearer_token_env_var=variable,
        )
        # The key is committed on its own: the box's entry issues from the row
        # whatever the agent step's transaction does, and so does the revoke.
        async with session_scope() as db:
            account = await Account.get_for_run(db, account_id)
            key = await get_druks_account_token(
                db, account.id, constants.BROWSER_TOOLS, name=f"{BROWSER_SERVER_NAME} {call_id}"
            )
            key_id, key_prefix = key.id, key.identity["token_prefix"]
        secret = SecretRef(
            name=variable.lower(), secret_id=key_id, host=urlsplit(server.url).hostname
        )
        token = secrets.token_urlsafe(32)
        try:
            async with session._borrow(client=client, token=token) as browser:
                lent = cls(f"{constants.AGENT_BROWSER_KEY_PREFIX}{key_prefix}", browser.id, token)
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
        if browser := await cls._load(f"{constants.AGENT_BROWSER_KEY_PREFIX}{key_prefix}"):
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
    ) -> tuple[str, StoredBrowserSession | None, BrowserLoginAnswer]:
        """The site of ``host``, the profile whose login the agent of the conversation
        uses for it, and whether the agent can use it now. The profile is the person's
        own first, else the shared one."""
        profile = await StoredBrowserSession.lookup(
            session, account_id=conversation.account_id, host=host
        )
        site = profile.site if profile else host.removeprefix("www.")
        if not profile or profile.status != BrowserSessionStatus.READY.value:
            answer = BrowserLoginAnswer.NO_LOGIN
        elif await BrowserPermission.exists(
            session,
            account=conversation.account,
            profile_id=profile.id,
            agent_id=conversation.agent_id,
        ):
            answer = BrowserLoginAnswer.READY
        else:
            answer = BrowserLoginAnswer.NOT_ALLOWED
        return site, profile, answer

    @classmethod
    async def navigate_in_turn(
        cls, session: AsyncSession, *, conversation: "Conversation", message: Message, url: str
    ) -> "AgentBrowser":
        """The turn's browser for the page at ``url``, opened with the login of the
        person who asks when the turn has none for its site yet. Makes it the browser
        of the turn's next tools. Raises when no login is Ready, or when the person has
        not allowed the agent on it. In a chat with cards, the answer names the card."""
        host = urlsplit(url).hostname
        if urlsplit(url).scheme not in ("http", "https") or not host:
            raise exceptions.BrowserAddressInvalidError(url)
        browser, site = await cls._find_in_turn(conversation.id, message.id, host)
        if not browser:
            site, profile, answer = await cls.get_login(session, conversation, host)
            if answer == BrowserLoginAnswer.NO_LOGIN:
                if conversation.has_cards:
                    ending = constants.CARD_MESSAGE.format(button="Sign in", action="signs in")
                else:
                    ending = get_settings_message(
                        site, conversation.agent_id, purpose="to sign in", action="sign in"
                    )
                raise exceptions.BrowserLoginNotReadyError(site, profile and profile.status, ending)
            if answer == BrowserLoginAnswer.NOT_ALLOWED:
                if conversation.has_cards:
                    ending = constants.CARD_MESSAGE.format(button="Allow", action="allows it")
                else:
                    ending = get_settings_message(
                        site, conversation.agent_id, purpose="to allow it", action="allow it"
                    )
                raise exceptions.BrowserNotAllowedError(site, ending)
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
        """Start a browser for the profile's site in the turn. No block holds it,
        because each tool call is its own request. Its state is never saved back to
        the profile."""
        token = secrets.token_urlsafe(32)
        env, proxy = sessions.get_launch_options(
            profile.site, client=BrowserClient.PINCHTAB, token=token, read_only=profile.is_read_only
        )
        host_id = await sessions.open_browser(profile, env=env, proxy=proxy)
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
                await sandbox_client.release(host_id=host_id)
                if not is_running:
                    raise exceptions.BrowserOutsideTurnError
                return current
            browser = cls(
                site_key, host_id, token, profile_id=profile.id, is_read_only=profile.is_read_only
            )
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
                "is_read_only": self.is_read_only,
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
