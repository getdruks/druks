import json
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlencode, urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account, PersonalAccessToken
from druks.browser import constants, exceptions, sessions
from druks.browser.enums import BrowserClient, BrowserLoginAnswer, BrowserSessionStatus
from druks.browser.models import BrowserPermission, StoredBrowserSession
from druks.browser.pinchtab import PinchTab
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


def _site_key(conversation_id: str, site: str) -> str:
    return f"{constants.AGENT_BROWSER_KEY_PREFIX}chat:{conversation_id}:site:{site}"


def _last_key(conversation_id: str) -> str:
    """The key of the site of the chat's last browser_navigate."""
    return f"{constants.AGENT_BROWSER_KEY_PREFIX}chat:{conversation_id}:last"


class AgentBrowser:
    """A browser that an agent drives through the browser tools: the borrowed
    browser of one agent call, or the browser of one site in a chat. Its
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
        # How this browser started. A change of the profile's switch closes it at the
        # agent's next call.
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
    async def get_for_chat(
        cls, session: AsyncSession, conversation: "Conversation"
    ) -> "AgentBrowser":
        """The browser of the chat's last browser_navigate."""
        site = await get_client().get(_last_key(conversation.id))
        if site and (browser := await cls._load_in_chat(session, conversation, site.decode())):
            return browser
        raise exceptions.AgentBrowserGoneError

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
    async def navigate_in_chat(
        cls, session: AsyncSession, *, conversation: "Conversation", url: str
    ) -> "AgentBrowser":
        """The chat's browser for the page at ``url``, opened with the login of the
        person who asks when the chat has none for its site. Makes it the browser
        of the chat's next tools. Raises when no login is Ready, or when the person has
        not allowed the agent on it. In a chat with cards, the answer names the card."""
        host = urlsplit(url).hostname
        if urlsplit(url).scheme not in ("http", "https") or not host:
            raise exceptions.BrowserAddressInvalidError(url)
        browser, site = await cls._find_in_chat(session, conversation, host)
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
            browser = await cls._open_in_chat(conversation, profile)
        await get_client().set(
            _last_key(conversation.id), site, ex=constants.CHAT_BROWSER_IDLE_SECONDS
        )
        return browser

    @classmethod
    async def _find_in_chat(
        cls, session: AsyncSession, conversation: "Conversation", host: str
    ) -> "tuple[AgentBrowser | None, str]":
        """The chat's browser whose site is ``host`` or a parent domain of it, with
        that site. A browser opens only its site and the subdomains of it."""
        labels = host.split(".")
        for index in range(len(labels)):
            site = ".".join(labels[index:])
            if browser := await cls._load_in_chat(session, conversation, site):
                return browser, site
        return None, ""

    @classmethod
    async def _load_in_chat(
        cls, session: AsyncSession, conversation: "Conversation", site: str
    ) -> "AgentBrowser | None":
        """The chat's open browser of ``site``, with its life renewed. The agent must
        still have the login that the browser started with: after a change of Read
        only, of Everyone, or of Allow, the browser closes here."""
        browser = await cls._load(_site_key(conversation.id, site))
        if not browser:
            return None
        _, profile, answer = await cls.get_login(session, conversation, site)
        if not (
            answer == BrowserLoginAnswer.READY
            and profile.id == browser.profile_id
            and profile.is_read_only == browser.is_read_only
        ):
            await cls.close_in_chat(conversation.id, site)
            return None
        expires_at = datetime.now(UTC) + timedelta(seconds=constants.CHAT_BROWSER_LEASE_SECONDS)
        await sandbox_client.set_expiry(host_id=browser.host_id, expires_at=expires_at)
        redis = get_client()
        await redis.expire(browser.record_key, constants.CHAT_BROWSER_IDLE_SECONDS)
        await redis.expire(_last_key(conversation.id), constants.CHAT_BROWSER_IDLE_SECONDS)
        return browser

    @classmethod
    async def _open_in_chat(
        cls, conversation: "Conversation", profile: StoredBrowserSession
    ) -> "AgentBrowser":
        """Start a browser for the profile's site in the chat. No block holds it,
        because each tool call is its own request. Its state is never saved back to
        the profile."""
        site_key = _site_key(conversation.id, profile.site)
        # A harness can call the tool twice at once: the second call waits for the
        # start, and gets the browser of the first.
        async with lock(f"lock:{site_key}"):
            if browser := await cls._load(site_key):
                return browser
            token = secrets.token_urlsafe(32)
            env, proxy = sessions.get_launch_options(
                profile.site,
                client=BrowserClient.PINCHTAB,
                token=token,
                read_only=profile.is_read_only,
            )
            host_id = await sessions.open_browser(
                profile, env=env, proxy=proxy, lease_seconds=constants.CHAT_BROWSER_LEASE_SECONDS
            )
            browser = cls(
                site_key, host_id, token, profile_id=profile.id, is_read_only=profile.is_read_only
            )
            await browser.save(constants.CHAT_BROWSER_IDLE_SECONDS)
        await profile.mark_used()
        return browser

    @classmethod
    async def close_in_chat(cls, conversation_id: str, site: str) -> None:
        """Close the chat's browser of ``site``. A second call does nothing."""
        redis = get_client()
        site_key = _site_key(conversation_id, site)
        if browser := await cls._load(site_key):
            await sandbox_client.release(host_id=browser.host_id)
        await redis.delete(site_key)
        if await redis.get(_last_key(conversation_id)) == site.encode():
            await redis.delete(_last_key(conversation_id))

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

    async def save(self, seconds: int = SANDBOX_HOST_LEASE_SECONDS) -> None:
        """Write the record, which lasts ``seconds``."""
        await get_client().set(self.record_key, self.record, ex=seconds)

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
