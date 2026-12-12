import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import asyncssh
import httpx
from drukbox_sdk.exceptions import SandboxNotFoundError
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account, PersonalAccessToken
from druks.browser import constants, exceptions, sessions
from druks.browser.enums import BrowserClient
from druks.browser.models import BrowserPermission, BrowserProfile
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
from druks.sandbox.exceptions import HostGone
from druks.sandbox.models import SecretRef
from druks.secrets.models import VaultSecret
from druks.settings import get_settings

if TYPE_CHECKING:
    from druks.chat.models import Conversation

logger = logging.getLogger(__name__)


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
        profile_id: str = "",
        is_read_only: bool = False,
    ) -> None:
        self.record_key = record_key
        self.host_id = host_id
        self.token = token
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
    async def _load(cls, record_key: str, seconds: int | None = None) -> "AgentBrowser | None":
        """The browser of the record. With ``seconds``, the record lasts that long again."""
        if record := await get_client().getex(record_key, ex=seconds):
            return cls(record_key, **json.loads(record))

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
        site = await get_client().getex(
            _last_key(conversation.id), ex=constants.CHAT_BROWSER_IDLE_SECONDS
        )
        if site and (browser := await cls._load_in_chat(session, conversation, site.decode())):
            return browser
        raise exceptions.AgentBrowserGoneError

    @classmethod
    async def navigate_in_chat(
        cls, session: AsyncSession, *, conversation: "Conversation", url: str
    ) -> "AgentBrowser":
        """The chat's browser for the page at ``url``, opened with the profile of the
        person who asks when the chat has none for its site. Makes it the browser
        of the chat's next tools. Raises when no profile is Ready, or when the person has
        not allowed the agent on it in this chat. The answer names the card of the reply."""
        host = urlsplit(url).hostname
        # A browser reads a backslash as a slash, and urlsplit does not, so the two can
        # find different hosts in one address.
        if urlsplit(url).scheme not in ("http", "https") or not host or "\\" in url:
            raise exceptions.BrowserAddressInvalidError(url)
        profile = await BrowserProfile.lookup(
            session, account_id=conversation.account_id, host=host
        )
        if not (profile and profile.is_ready):
            site = profile.site if profile else BrowserProfile.get_site(host)
            ending = get_card_message(conversation, button="Sign in", action="signs in")
            raise exceptions.BrowserProfileNotReadyError(site, profile and profile.status, ending)
        if not await BrowserPermission.exists(
            session, conversation_id=conversation.id, profile_id=profile.id
        ):
            ending = get_card_message(conversation, button="Allow", action="allows it")
            raise exceptions.BrowserNotAllowedError(profile.site, ending)
        browser = await cls._load_in_chat(session, conversation, profile.site)
        if not browser:
            browser = await cls._open_in_chat(conversation, profile)
        await get_client().set(
            _last_key(conversation.id), profile.site, ex=constants.CHAT_BROWSER_IDLE_SECONDS
        )
        return browser

    @classmethod
    async def _load_in_chat(
        cls, session: AsyncSession, conversation: "Conversation", site: str
    ) -> "AgentBrowser | None":
        """The chat's open browser of ``site``, with its life renewed. The agent must
        still have the profile that the browser started with: after a change of Read
        only, or when the permission is gone, the browser closes here. A browser whose
        box is gone closes here too."""
        browser = await cls._load(
            _site_key(conversation.id, site), constants.CHAT_BROWSER_IDLE_SECONDS
        )
        if not browser:
            return
        profile = await BrowserProfile.lookup(
            session, account_id=conversation.account_id, host=site
        )
        has_same_profile = (
            profile
            and profile.is_ready
            and profile.id == browser.profile_id
            and profile.is_read_only == browser.is_read_only
            and await BrowserPermission.exists(
                session, conversation_id=conversation.id, profile_id=profile.id
            )
        )
        if not has_same_profile:
            await cls.close_in_chat(conversation.id, site)
            return
        expires_at = datetime.now(UTC) + timedelta(seconds=constants.CHAT_BROWSER_LEASE_SECONDS)
        try:
            await sandbox_client.set_expiry(host_id=browser.host_id, expires_at=expires_at)
        except SandboxNotFoundError:
            await cls.close_in_chat(conversation.id, site)
            return
        return browser

    @classmethod
    async def _open_in_chat(
        cls, conversation: "Conversation", profile: BrowserProfile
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
        if browser := await cls._load(_site_key(conversation_id, site)):
            await sandbox_client.release(host_id=browser.host_id)
            await get_client().delete(browser.record_key)

    async def save(self, seconds: int = SANDBOX_HOST_LEASE_SECONDS) -> None:
        """Write the record, which lasts ``seconds``."""
        record = {
            "host_id": self.host_id,
            "token": self.token,
            "profile_id": self.profile_id,
            "is_read_only": self.is_read_only,
        }
        await get_client().set(self.record_key, json.dumps(record), ex=seconds)

    @asynccontextmanager
    async def pinchtab(self):
        """The bridge in the browser's box. One tool at a time: a harness can call two
        at once, and both would open a tab. When Chrome or its box dies, a chat's browser
        closes, and the next browser_navigate starts a new one."""
        try:
            async with (
                lock(f"lock:{self.record_key}"),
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
            # The browser of an agent call names no profile. Its box stays: Druks stores
            # the profile from it after the call.
            if self.profile_id:
                logger.warning("the browser in sandbox host %s died: %r", self.host_id, error)
                await sandbox_client.release(host_id=self.host_id)
                raise exceptions.AgentBrowserGoneError from error
            raise
