import json
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import sqlalchemy
from sqlalchemy import ForeignKey, Index, func, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, defer, mapped_column
from sqlalchemy_encrypted_field import EncryptedBytesField, SecretBytes

from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.browser import constants, exceptions
from druks.browser.enums import BrowserSessionStatus
from druks.chat.models import Conversation
from druks.core.models import SoftDelete, Uuid7Pk, uuid7_str
from druks.durable.models import AgentCall, Run
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.files import File, FileField
from druks.files.models import FileRecord
from druks.models import Base

if TYPE_CHECKING:
    from druks.browser.agent_browsers import AgentBrowser


def _get_storage_state(stored: SecretBytes | None) -> dict:
    """The storage state in ``stored``, as Playwright keeps it: the cookies, and the
    storage of each origin. An owner with no sign-in has an empty one."""
    if stored:
        return json.loads(stored.decrypt())
    return {"cookies": [], "origins": []}


def _is_served(host: str, site: str) -> bool:
    """Whether the site serves the host: the host is the site, or a subdomain of it."""
    return host == site or host.endswith(f".{site}")


def _get_cookie_key(cookie: dict) -> tuple[str, str, str]:
    """What a browser knows a cookie by: a new cookie with the same three replaces it."""
    return cookie["name"], cookie["domain"], cookie["path"]


def _uses_cookie(sites: Collection[str], cookie: dict) -> bool:
    """Whether a page of one of the sites gets the cookie. A page of a subdomain of a site
    is a page of that site. A cookie whose domain starts with a dot also goes to each page
    below that domain. A cookie with no dot goes only to the pages of its own host."""
    is_for_subdomains = cookie["domain"].startswith(".")
    host = cookie["domain"].removeprefix(".").lower()
    return any(
        _is_served(host, site) or (is_for_subdomains and _is_served(site, host)) for site in sites
    )


def _uses_origin(sites: Collection[str], origin: dict) -> bool:
    """Whether one of the sites serves the origin of this storage."""
    host = urlsplit(origin["origin"]).hostname or ""
    return any(_is_served(host, site) for site in sites)


def _get_used_part(state: dict, sites: Collection[str]) -> dict:
    """The part of a storage state that the sites use: each cookie that a page of one of
    them gets, and the storage of each origin that one of them serves."""
    return {
        "cookies": [cookie for cookie in state["cookies"] if _uses_cookie(sites, cookie)],
        "origins": [origin for origin in state["origins"] if _uses_origin(sites, origin)],
    }


def _get_unused_part(state: dict, sites: Collection[str]) -> dict:
    """The part of a storage state that none of the sites uses."""
    return {
        "cookies": [cookie for cookie in state["cookies"] if not _uses_cookie(sites, cookie)],
        "origins": [origin for origin in state["origins"] if not _uses_origin(sites, origin)],
    }


class BrowserProfile(Base, Uuid7Pk, SoftDelete):
    """A browser profile: the login of one owner for one site, and the rules for its
    use. It belongs to one person, or to nobody: then it is the shared profile of the
    installation for the site, and an admin keeps it. The site serves itself and its
    subdomains. The state of the login is a part of the ``BrowserState`` of the owner."""

    __tablename__ = "browser_profiles"
    __table_args__ = (
        sqlalchemy.CheckConstraint(
            "status IN ('needs_login', 'ready', 'stale')",
            name="browser_profiles_status_check",
        ),
        sqlalchemy.CheckConstraint("site = lower(site)", name="browser_profiles_site_lower_check"),
        Index(
            "browser_profiles_account_site_key",
            "account_id",
            "site",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "browser_profiles_shared_site_key",
            "site",
            unique=True,
            postgresql_where=text("account_id IS NULL AND deleted_at IS NULL"),
        ),
    )

    # A shared profile has no account. A person with no profile of their own for the
    # site uses it.
    account_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    site: Mapped[str] = mapped_column(sqlalchemy.String(constants.SITE_MAX_LENGTH))
    # The kinds of the workflows that the person lets use the profile.
    workflows: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    # The browser drops each request that is not a GET. A browser that holds more than
    # one login, of a chat or of a step of a manifest file, drops only the requests to
    # the domains of this login.
    is_read_only: Mapped[bool] = mapped_column(default=True)
    status: Mapped[str] = mapped_column(
        sqlalchemy.String(16), default=BrowserSessionStatus.NEEDS_LOGIN.value
    )
    # The archive of a Chrome profile directory, for a login that Druks saved before it
    # kept one state for each owner. A browser reads the state out of it at the first
    # use of the profile, and the profile then keeps none. The column keeps the name
    # ``payload``, because that name is part of the encryption of each stored archive.
    profile_directory: Mapped[SecretBytes] = EncryptedBytesField(name="payload", default=b"")
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)

    @hybrid_property
    def is_shared(self) -> bool:
        return not self.account_id

    @is_shared.inplace.expression
    @classmethod
    def _is_shared(cls) -> sqlalchemy.ColumnElement[bool]:
        return cls.account_id.is_(None)

    @property
    def is_ready(self) -> bool:
        return self.status == BrowserSessionStatus.READY

    @staticmethod
    def get_site(host: str) -> str:
        """The site of a new profile that serves ``host``: the host with no www label, so
        that the profile also serves the other hosts of the site."""
        return host.removeprefix("www.")

    @classmethod
    async def create(
        cls, session: AsyncSession, *, account: Account | None, site: str, is_read_only: bool
    ) -> "BrowserProfile":
        """Make a profile of ``account`` for the site. With no account, make the shared
        profile of the installation."""
        site = site.strip().lower()
        if len(site) > constants.SITE_MAX_LENGTH or not constants.SITE_RE.match(site):
            raise exceptions.BrowserSiteInvalidError(site)
        profile = cls(account_id=account and account.id, site=site, is_read_only=is_read_only)
        try:
            # The unique indexes decide a clash, so two calls at once get the same answer
            # as two calls in a row. The savepoint flushes the profile when it closes, and
            # the session lives on after a clash.
            async with session.begin_nested():
                session.add(profile)
        except IntegrityError as error:
            if account:
                raise exceptions.BrowserProfileExistsError(site) from error
            raise exceptions.BrowserProfileSharedError(site) from error
        return profile

    @classmethod
    async def get_or_create_own(
        cls, session: AsyncSession, *, account: Account, host: str
    ) -> "BrowserProfile":
        """The profile of ``account`` itself that serves ``host``, which the person signs
        in to when an agent needs their login. With none, make one with Read only on. It
        gets the site of the shared profile for the host, so that it serves the same
        hosts, or else the site of the host."""
        profile = await cls.lookup(session, account=account, host=host)
        if profile and not profile.is_shared:
            return profile
        site = cls.get_site(host)
        if profile:
            site = profile.site
        return await cls.create(session, account=account, site=site, is_read_only=True)

    async def update(self, *, is_read_only: bool) -> None:
        self.is_read_only = is_read_only
        await self.session.flush()

    @classmethod
    def is_visible_to(cls, account: Account | None) -> sqlalchemy.ColumnElement[bool]:
        """The account's own profiles and the shared ones. With no account, only the
        shared ones: a run that no person started has no person."""
        if not account:
            return cls.is_shared
        return sqlalchemy.or_(cls.account_id == account.id, cls.is_shared)

    @classmethod
    async def lookup(
        cls, session: AsyncSession, *, account: Account | None, host: str
    ) -> "BrowserProfile | None":
        """The profile that serves ``host`` for the account: its own profile
        first, in any state, else the shared one. When two sites fit, the longest
        wins."""
        labels = host.lower().split(".")
        sites = [".".join(labels[index:]) for index in range(len(labels))]
        return await session.scalar(
            select(cls)
            .options(defer(cls.profile_directory))
            .where(cls.is_active, cls.site.in_(sites), cls.is_visible_to(account))
            .order_by(cls.is_shared, func.length(cls.site).desc())
            .limit(1)
        )

    @classmethod
    async def list_for_account(
        cls, session: AsyncSession, account: Account
    ) -> list["BrowserProfile"]:
        """The account's own profiles and the shared ones. Another person's profile is in
        no list."""
        return list(
            await session.scalars(
                select(cls)
                .options(defer(cls.profile_directory))
                .where(cls.is_active, cls.is_visible_to(account))
                .order_by(cls.site, cls.created_at)
            )
        )

    @classmethod
    async def list_usable(
        cls,
        session: AsyncSession,
        *,
        account: Account | None,
        conversation: Conversation | None = None,
        workflow: str | None = None,
    ) -> list["BrowserProfile"]:
        """The profiles that an agent of ``account`` can use now. In a chat, they are the
        profiles that have a permission in ``conversation``. In a step, they are each
        shared profile, which needs no Allow, and each profile of the person that
        allows the workflow ``workflow``. A workflow that no person started has no
        account and no ``workflow``. A shared profile is not one of them when the person
        now has a profile of their own for its site."""
        statement = (
            select(cls)
            .options(defer(cls.profile_directory))
            .where(cls.is_active, cls.is_visible_to(account))
        )
        if conversation:
            statement = statement.join(
                BrowserPermission, BrowserPermission.profile_id == cls.id
            ).where(
                BrowserPermission.conversation_id == conversation.id,
                BrowserPermission.expires_at > Base.utc_now(),
            )
        else:
            statement = statement.where(
                sqlalchemy.or_(cls.is_shared, cls.workflows.contains([workflow]))
            )
        return [
            profile
            for profile in await session.scalars(statement)
            if not profile.is_shared
            or await cls.lookup(session, account=account, host=profile.site) == profile
        ]

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, profile_id: str, account: Account
    ) -> "BrowserProfile":
        """A profile that the account keeps: its own, or a shared one when the account is
        an admin. Another person's profile does not exist for the account. A shared one is
        refused to a person who is no admin."""
        profile = await session.scalar(
            select(cls)
            .options(defer(cls.profile_directory))
            .where(
                cls.id == profile_id,
                cls.is_active,
                cls.is_visible_to(account),
            )
        )
        if not profile:
            raise ObjectNotFound("browser profile", {"id": profile_id})
        if profile.is_shared and not account.is_admin:
            raise PermissionDenied(
                f"Only an admin can change the shared browser profile for {profile.site!r}."
            )
        return profile

    async def mark_stale(self) -> None:
        self.status = BrowserSessionStatus.STALE.value
        await self.session.flush()

    async def allow(self, workflow: str) -> None:
        """Let the workflow of the kind ``workflow`` use the profile."""
        # Two workflows can get their Allow at the same moment. The one statement keeps
        # both.
        await self.session.execute(
            sqlalchemy.update(BrowserProfile)
            .where(BrowserProfile.id == self.id, ~BrowserProfile.workflows.contains([workflow]))
            .values(workflows=BrowserProfile.workflows + [workflow])
        )
        await self.session.refresh(self, ["workflows"])

    async def mark_used(self) -> None:
        self.last_used_at = Base.utc_now()
        await self.session.flush()

    async def get_sibling_sign_ins(self) -> dict[str, datetime | None]:
        """The time of the last sign-in to each other profile of the owner of this one,
        by the site of that profile."""
        rows = await self.session.execute(
            select(BrowserProfile.site, BrowserProfile.last_refreshed_at).where(
                BrowserProfile.is_active,
                BrowserProfile.account_id.is_not_distinct_from(self.account_id),
                BrowserProfile.id != self.id,
            )
        )
        return dict(rows.all())

    async def save_login(self, storage_state: bytes) -> None:
        """Keep the login of a person who just signed in to the profile.
        ``storage_state`` is the storage state of the whole browser of the sign-in. The
        profile keeps the part that it uses, becomes Ready, and ``last_refreshed_at``
        moves. The state of the owner also keeps what no profile uses, such as the state
        of a sign-in service."""
        owner_state = await self._lock_state()
        if self.is_active:
            await owner_state.write(self, storage_state, loaded_at=None)
            # The state takes the place of a stored profile directory.
            self.profile_directory = b""  # type: ignore[assignment] — the column takes plaintext in, hands SecretBytes back
            self.status = BrowserSessionStatus.READY.value
            self.last_refreshed_at = Base.utc_now()
            await self.session.flush()

    async def update_login(self, storage_state: bytes, *, loaded_at: datetime) -> None:
        """Keep the state that a browser brings back for the login of the profile: the
        browser of a step, or a browser that read the state out of a stored profile
        directory. ``storage_state`` is the storage state of the whole browser, and
        ``loaded_at`` is the time when the browser loaded the login. The status and the
        time of the profile stay, so a browser that holds the login knows that no person
        signed in again. The update replaces nothing that a sign-in after ``loaded_at``
        wrote. After a sign-in to this profile, it stores nothing."""
        owner_state = await self._lock_state()
        has_newer_sign_in = bool(self.last_refreshed_at and self.last_refreshed_at > loaded_at)
        if self.is_active and not has_newer_sign_in:
            await owner_state.write(self, storage_state, loaded_at=loaded_at)
            # The state takes the place of a stored profile directory.
            self.profile_directory = b""  # type: ignore[assignment] — the column takes plaintext in, hands SecretBytes back
            await self.session.flush()

    async def _lock_state(self) -> "BrowserState":
        """The state of the owner of the profile and the row of the profile, both with
        a lock, for a write of the login."""
        # Each save and each delete takes the state of the owner first, and then the row
        # of the profile, so two of them never wait for each other.
        owner_state = await BrowserState.get_for_update(self.session, self)
        # A delete or a sign-in can land while a borrow or a sign-in window holds this
        # row. The locked read sees it, so a deleted profile never gets its state back.
        # The lock leaves the key of the row free, so that a recording of the same
        # request can name the profile from a session of its own.
        await self.session.refresh(
            self, ["deleted_at", "last_refreshed_at"], with_for_update={"key_share": True}
        )
        return owner_state

    async def delete(self) -> None:
        """Mark the profile deleted and drop the state of its login and the permissions
        on it. The row stays."""
        # A save of the profile locks the state of its owner and then its row. The
        # delete takes the two in the same order.
        owner_state = await BrowserState.get_for_update(self.session, self)
        await self.session.refresh(self, ["deleted_at"], with_for_update=True)
        await owner_state.remove(self)
        self.deleted_at = Base.utc_now()
        self.profile_directory = b""  # type: ignore[assignment] — the column takes plaintext in, hands SecretBytes back
        await self.session.execute(
            sqlalchemy.delete(BrowserPermission).where(BrowserPermission.profile_id == self.id)
        )
        await self.session.flush()


class BrowserState(Base, Uuid7Pk):
    """The saved state of the browser of one owner: a person, or nobody, and then it is
    the state of the shared browser of the installation. It is one storage state, with
    the cookies and the storage of each site that the owner signed in to. A profile of
    the owner uses a part of it: each cookie that a page of its site gets, and the
    storage of its site. Two profiles can use one cookie, such as a cookie of a parent
    domain of both sites. What no profile uses, such as the state of a sign-in service,
    goes only to a sign-in window."""

    __tablename__ = "browser_states"
    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "account_id", name="browser_states_account_key", postgresql_nulls_not_distinct=True
        ),
    )

    # The shared state has no account.
    account_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    storage_state: Mapped[SecretBytes] = EncryptedBytesField(default=b"")

    @classmethod
    async def get_for_update(cls, session: AsyncSession, profile: BrowserProfile) -> "BrowserState":
        """The state of the owner of ``profile``, with a lock on its row. An owner with
        no sign-in gets an empty one."""
        # Two writers can make the row of an owner at the same moment. The constraint
        # keeps one row, and the lock then gives it to one writer at a time.
        await session.execute(
            insert(cls)
            .values(id=uuid7_str(), account_id=profile.account_id, storage_state=b"")
            .on_conflict_do_nothing()
        )
        # The session can hold the row from an earlier write, with the state of that time.
        return await session.scalar(
            select(cls)
            .where(cls.account_id.is_not_distinct_from(profile.account_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    @classmethod
    async def read(
        cls, session: AsyncSession, profiles: Sequence[BrowserProfile], *, is_sign_in: bool = False
    ) -> bytes:
        """The storage state that a browser with the logins of ``profiles`` starts with.
        The profiles have one owner. The browser gets the part of the state of the
        owner that the profiles use. The window of a sign-in gets the whole state: the
        person signs in there as in a browser of their own."""
        [account_id] = {profile.account_id for profile in profiles}
        stored = await session.scalar(
            select(cls.storage_state).where(cls.account_id.is_not_distinct_from(account_id))
        )
        state = _get_storage_state(stored)
        if not is_sign_in:
            state = _get_used_part(state, {profile.site for profile in profiles})
        return json.dumps(state).encode()

    async def write(
        self, profile: BrowserProfile, new_state: bytes, *, loaded_at: datetime | None
    ) -> None:
        """Put the part of ``new_state`` that ``profile`` uses in this state, in place
        of the part that the state had. ``new_state`` is the storage state of a whole
        browser. A sign-in has no ``loaded_at``, and it also replaces what no profile of
        the owner uses. A browser that loaded this state at ``loaded_at`` does not
        replace a cookie, or the storage of an origin, that another profile uses
        whose person signed in after that time. What only the other profiles of the
        owner use stays."""
        new = json.loads(new_state)
        login = _get_used_part(new, [profile.site])
        old = _get_storage_state(self.storage_state)
        kept = _get_unused_part(old, [profile.site])
        sign_ins = await profile.get_sibling_sign_ins()
        if loaded_at:
            # A time has no part of a second, so a sign-in in the second of the load
            # counts as one after it.
            newer_sites = [
                site
                for site, signed_in_at in sign_ins.items()
                if signed_in_at and signed_in_at >= loaded_at
            ]
            old_login = _get_used_part(old, [profile.site])
            newer = _get_used_part(old_login, newer_sites)
            cookies = {_get_cookie_key(cookie) for cookie in newer["cookies"]}
            origins = {origin["origin"] for origin in newer["origins"]}
            login = {
                "cookies": [
                    cookie for cookie in login["cookies"] if _get_cookie_key(cookie) not in cookies
                ],
                "origins": [
                    origin for origin in login["origins"] if origin["origin"] not in origins
                ],
            }
            parts = [kept, newer, login]
        else:
            kept = _get_used_part(kept, sign_ins)
            rest = _get_unused_part(new, [profile.site, *sign_ins])
            parts = [kept, login, rest]
        merged = {
            "cookies": [cookie for part in parts for cookie in part["cookies"]],
            "origins": [origin for part in parts for origin in part["origins"]],
        }
        self.storage_state = json.dumps(merged).encode()  # type: ignore[assignment] — the column takes plaintext in, hands SecretBytes back
        await self.session.flush()

    async def remove(self, profile: BrowserProfile) -> None:
        """Drop from this state what only ``profile`` uses. What a sign-in kept of a
        sign-in service goes too, because Druks does not know which profile it was for.
        What another profile of the owner uses stays."""
        stored = _get_storage_state(self.storage_state)
        kept = _get_used_part(stored, await profile.get_sibling_sign_ins())
        self.storage_state = json.dumps(kept).encode()  # type: ignore[assignment] — the column takes plaintext in, hands SecretBytes back
        await self.session.flush()


class BrowserPermission(Base, Uuid7Pk):
    """A person's leave for the agent of one chat to use a browser profile. It ends
    PERMISSION_DAYS days after the person gives it."""

    __tablename__ = "browser_permissions"
    __table_args__ = (
        Index("browser_permissions_key", "conversation_id", "profile_id", unique=True),
    )

    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    profile_id: Mapped[str] = mapped_column(ForeignKey("browser_profiles.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    expires_at: Mapped[datetime]

    @classmethod
    async def allow(cls, session: AsyncSession, *, conversation_id: str, profile_id: str) -> None:
        """Allow the agent of the conversation on the profile. A second call gives the
        permission its full time again."""
        expires_at = Base.utc_now() + timedelta(days=constants.PERMISSION_DAYS)
        await session.execute(
            insert(cls)
            .values(
                id=uuid7_str(),
                conversation_id=conversation_id,
                profile_id=profile_id,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=["conversation_id", "profile_id"],
                set_={"expires_at": expires_at},
            )
        )

    @classmethod
    async def exists(cls, session: AsyncSession, *, conversation_id: str, profile_id: str) -> bool:
        return bool(
            await session.scalar(
                select(cls.id).where(
                    cls.conversation_id == conversation_id,
                    cls.profile_id == profile_id,
                    cls.expires_at > Base.utc_now(),
                )
            )
        )

    @classmethod
    async def list_for_account(
        cls, session: AsyncSession, account: Account
    ) -> Sequence[sqlalchemy.Row]:
        """The permissions that the account gave and that still hold, each with the title
        of its chat. A permission in a deleted chat is in no list."""
        permissions = await session.execute(
            select(cls.id, cls.profile_id, cls.conversation_id, cls.expires_at, Conversation.title)
            .join(Conversation, cls.conversation_id == Conversation.id)
            .where(
                Conversation.account_id == account.id,
                Conversation.is_active,
                Conversation.in_current_scope(),
                cls.expires_at > Base.utc_now(),
            )
            .order_by(cls.created_at)
        )
        return permissions.all()

    @classmethod
    async def remove(
        cls, session: AsyncSession, *, account: Account, profile_id: str, permission_id: str
    ) -> None:
        """Take back a permission that the account gave. Another person's permission does
        not exist."""
        own_conversations = select(Conversation.id).where(Conversation.account_id == account.id)
        removed = await session.scalar(
            sqlalchemy.delete(cls)
            .where(
                cls.id == permission_id,
                cls.profile_id == profile_id,
                cls.conversation_id.in_(own_conversations),
            )
            .returning(cls.id)
        )
        if not removed:
            raise ObjectNotFound("browser permission", {"id": permission_id})


class BrowserRecording(Base, Uuid7Pk):
    """What an agent did in one open browser, as entries in order. It outlives its run, so
    that the last reap finds its screenshots."""

    __tablename__ = "browser_recordings"
    __table_args__ = (
        Index("browser_recordings_last_step_at_idx", "last_step_at"),
        Index("browser_recordings_conversation_id_idx", "conversation_id"),
        Index("browser_recordings_agent_call_id_idx", "agent_call_id"),
    )

    # None for a browser with no site, as the browser of a chat.
    site: Mapped[str | None]
    # The key of the browser's record in Redis. The browser is open while that record
    # names this recording.
    browser_key: Mapped[str]
    profile_id: Mapped[str | None] = mapped_column(ForeignKey("browser_profiles.id"))
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="SET NULL")
    )
    agent_call_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_calls.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime]
    last_step_at: Mapped[datetime]

    @property
    def expires_at(self) -> datetime:
        return self.last_step_at + timedelta(days=constants.RECORDING_DAYS)

    @property
    def has_shared_logins(self) -> bool:
        """Whether the browser is the one of a chat or of a step that holds the shared
        logins. The other browser of that chat or step holds the logins of its person."""
        return self.browser_key.endswith(constants.SHARED_BROWSER_SUFFIX)

    @classmethod
    async def add_step(
        cls,
        session: AsyncSession,
        browser: "AgentBrowser",
        *,
        started_at: datetime,
        pauses: list[dict],
        **fields,
    ) -> "BrowserEntry":
        """Add a step and the pauses before it, each as the fields of its entry. The first
        step makes the recording, so a browser that no agent used has none."""
        await session.execute(
            insert(cls)
            .values(
                id=browser.recording_id,
                site=browser.site,
                browser_key=browser.record_key,
                profile_id=browser.profile_id,
                conversation_id=browser.conversation_id,
                agent_call_id=browser.agent_call_id,
                started_at=min([started_at, *(pause["started_at"] for pause in pauses)]),
                last_step_at=started_at,
            )
            # The browser of a step can get the login of its person after its first step.
            .on_conflict_do_update(
                index_elements=["id"],
                set_={"last_step_at": started_at, "profile_id": browser.profile_id},
            )
        )
        for pause in pauses:
            await BrowserEntry.create(session, browser.recording_id, **pause)
        return await BrowserEntry.create(
            session, browser.recording_id, started_at=started_at, **fields
        )

    @classmethod
    async def _select_for_account(cls, account: Account) -> sqlalchemy.Select:
        """The recordings that the account can see. A private profile's recording shows
        only to its person, and not to an admin. The person must also see the run, until
        the run is gone. A browser with no site has no profile. The browser of a chat has
        none either, and it can hold each private profile of the person of the chat, so
        its recording shows only to that person."""
        owns_profile = BrowserProfile.account_id == account.id
        can_see_chat = sqlalchemy.and_(
            Conversation.is_active,
            Conversation.account_id == account.id,
            Conversation.in_current_scope(),
        )
        can_see_run = sqlalchemy.and_(
            Run.kind.in_(await account.list_workflow_names()), Run.is_visible_to(account)
        )
        has_no_source = sqlalchemy.and_(cls.conversation_id.is_(None), cls.agent_call_id.is_(None))
        can_delete = sqlalchemy.or_(
            account.is_admin, owns_profile, Conversation.account_id == account.id
        )
        return (
            select(
                cls,
                Conversation.title,
                Run.id.label("run_id"),
                Run.kind,
                Run.subject_key,
                func.coalesce(Agent.name, AgentCall.agent).label("agent"),
                # Null without a profile and a chat.
                func.coalesce(can_delete, False).label("can_delete"),
            )
            .outerjoin(BrowserProfile, BrowserProfile.id == cls.profile_id)
            .outerjoin(Conversation, Conversation.id == cls.conversation_id)
            .outerjoin(Agent, Agent.id == Conversation.agent_id)
            .outerjoin(AgentCall, AgentCall.id == cls.agent_call_id)
            .outerjoin(Run, Run.id == AgentCall.run_id)
            .where(
                cls.last_step_at > Base.utc_now() - timedelta(days=constants.RECORDING_DAYS),
                sqlalchemy.or_(cls.profile_id.is_(None), BrowserProfile.is_visible_to(account)),
                sqlalchemy.or_(
                    can_see_chat, can_see_run, sqlalchemy.and_(has_no_source, owns_profile)
                ),
            )
        )

    @classmethod
    async def list_for_account(
        cls,
        session: AsyncSession,
        account: Account,
        *,
        site: str | None = None,
        conversation_id: str | None = None,
        agent_call_id: str | None = None,
    ) -> Sequence[sqlalchemy.Row]:
        """The recordings that the account can see, newest first: all of them, or those of
        one site, one chat, or one agent call."""
        statement = await cls._select_for_account(account)
        if site:
            statement = statement.where(cls.site == site)
        if conversation_id:
            statement = statement.where(cls.conversation_id == conversation_id)
        if agent_call_id:
            statement = statement.where(cls.agent_call_id == agent_call_id)
        newest = statement.order_by(cls.last_step_at.desc()).limit(constants.RECORDINGS_LISTED)
        return (await session.execute(newest)).all()

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, recording_id: str, account: Account
    ) -> sqlalchemy.Row:
        statement = await cls._select_for_account(account)
        if row := (await session.execute(statement.where(cls.id == recording_id))).first():
            return row
        raise ObjectNotFound("browser recording", {"id": recording_id})

    async def delete(self) -> None:
        """Delete the recording with its entries. The files task removes their screenshots and
        screen recordings."""
        is_own_file = sqlalchemy.exists().where(
            BrowserEntry.recording_id == self.id,
            FileRecord.id.in_([BrowserEntry.screenshot, BrowserEntry.screen_recording]),
        )
        await self.session.execute(
            sqlalchemy.update(FileRecord).where(is_own_file).values(deleted_at=Base.utc_now())
        )
        await self.session.delete(self)
        await self.session.flush()

    @classmethod
    async def reap(cls, session: AsyncSession) -> None:
        """Delete each recording whose last step is RECORDING_DAYS days old."""
        cutoff = Base.utc_now() - timedelta(days=constants.RECORDING_DAYS)
        for recording in await session.scalars(select(cls).where(cls.last_step_at <= cutoff)):
            await recording.delete()


class BrowserEntry(Base, Uuid7Pk):
    """A moment of a recording: a step of the agent with its screen recording and a screenshot
    of its result, or a screen recording of the pause between two steps."""

    __tablename__ = "browser_entries"
    __table_args__ = (
        sqlalchemy.CheckConstraint(
            "num_nonnulls(screenshot, step, screen_recording) >= 1",
            name="browser_entries_content_check",
        ),
        Index("browser_entries_recording_id_started_at_idx", "recording_id", "started_at"),
        Index("browser_entries_screenshot_key", "screenshot", unique=True),
        Index("browser_entries_screen_recording_key", "screen_recording", unique=True),
    )

    recording_id: Mapped[str] = mapped_column(
        ForeignKey("browser_recordings.id", ondelete="CASCADE")
    )
    started_at: Mapped[datetime]
    screenshot: Mapped[File | None] = FileField()
    screen_recording: Mapped[File | None] = FileField()
    # In seconds.
    screen_recording_duration: Mapped[float | None]
    # Where the step clicked on the page, and the size of the page, in pixels. ``elapsed`` is
    # the second of the screen recording.
    click: Mapped[dict[str, float] | None] = mapped_column(JSONB(none_as_null=True))
    step: Mapped[str | None]
    address: Mapped[str | None]

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        recording_id: str,
        *,
        screenshot: bytes | None = None,
        screen_recording: bytes | None = None,
        **fields,
    ) -> "BrowserEntry":
        # The platform's own app keeps the files, and no person uploaded them.
        if screenshot:
            fields["screenshot"] = await File.create(
                name="browser.jpg",
                content_type="image/jpeg",
                content=screenshot,
                app="core",
                uploaded_by=None,
            )
        if screen_recording:
            fields["screen_recording"] = await File.create(
                name="browser.mp4",
                content_type="video/mp4",
                content=screen_recording,
                app="core",
                uploaded_by=None,
            )
        entry = cls(recording_id=recording_id, **fields)
        session.add(entry)
        await session.flush()
        return entry

    @classmethod
    def _timeline(cls, recording_ids: list[str]) -> sqlalchemy.Subquery:
        """The entries with the seconds that the player shows each one."""
        next_started_at = func.lead(cls.started_at).over(
            partition_by=cls.recording_id, order_by=(cls.started_at, cls.id)
        )
        wait = func.coalesce(sqlalchemy.extract("epoch", next_started_at - cls.started_at), 0)
        return (
            select(
                cls.id,
                cls.recording_id,
                cls.started_at,
                cls.step,
                cls.address,
                cls.screenshot,
                cls.screen_recording,
                cls.click,
                # A screen recording plays to its end. Greatest ignores the null of an entry
                # without one.
                func.greatest(
                    cls.screen_recording_duration,
                    func.least(wait, constants.MAX_PLAYED_GAP_SECONDS),
                ).label("duration"),
            )
            .where(cls.recording_id.in_(recording_ids))
            .subquery()
        )

    @classmethod
    async def list_for_recording(
        cls, session: AsyncSession, recording_id: str
    ) -> Sequence[sqlalchemy.Row]:
        """The entries in order, each with its time in the player."""
        timeline = cls._timeline([recording_id]).c
        order = (timeline.started_at, timeline.id)
        end = func.sum(timeline.duration).over(order_by=order)
        rows = await session.execute(
            select(timeline, (end - timeline.duration).label("elapsed")).order_by(*order)
        )
        return rows.all()

    @classmethod
    async def list_summaries(
        cls, session: AsyncSession, recording_ids: list[str]
    ) -> dict[str, sqlalchemy.Row]:
        """The first screenshot and the played time of each recording, keyed by its id."""
        timeline = cls._timeline(recording_ids).c
        rows = await session.execute(
            select(
                timeline.recording_id,
                # uuid7 ids are time-ordered, so the smallest is the first screenshot.
                func.min(timeline.screenshot).label("screenshot"),
                func.sum(timeline.duration).label("duration"),
            ).group_by(timeline.recording_id)
        )
        return {row.recording_id: row for row in rows}
