import re
from contextlib import asynccontextmanager
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, defer, mapped_column
from sqlalchemy_encrypted_field import EncryptedBytesField, SecretBytes

from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.browser.constants import SITE_MAX_LENGTH
from druks.browser.enums import BrowserSessionPayloadFormat, BrowserSessionStatus
from druks.browser.exceptions import (
    BrowserProfileExistsError,
    BrowserProfileSharedError,
    BrowserSiteInvalidError,
)
from druks.core.models import SoftDelete, Uuid7Pk, uuid7_str
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.models import Base

# A bare host: labels of letters, digits and hyphens, with at least one dot.
SITE_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


class StoredBrowserSession(Base, Uuid7Pk, SoftDelete):
    """A browser profile: the stored login of one person for one site. The site
    serves itself and its subdomains."""

    __tablename__ = "browser_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('needs_login', 'ready', 'stale')",
            name="browser_sessions_status_check",
        ),
        CheckConstraint(
            "payload_format IN ('storage_state', 'profile_dir')",
            name="browser_sessions_payload_format_check",
        ),
        CheckConstraint("site = lower(site)", name="browser_sessions_site_lower_check"),
        Index(
            "browser_sessions_account_site_key",
            "account_id",
            "site",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "browser_sessions_shared_site_key",
            "site",
            unique=True,
            postgresql_where=text("is_shared AND deleted_at IS NULL"),
        ),
    )

    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    site: Mapped[str] = mapped_column(String(SITE_MAX_LENGTH))
    # A person with no profile of their own for the site uses a shared one.
    is_shared: Mapped[bool] = mapped_column(default=False)
    # The browser drops each request that is not a GET.
    is_read_only: Mapped[bool] = mapped_column(default=True)
    status: Mapped[str] = mapped_column(String(16), default=BrowserSessionStatus.NEEDS_LOGIN.value)
    payload_format: Mapped[str] = mapped_column(
        String(16), default=BrowserSessionPayloadFormat.PROFILE_DIR.value
    )
    payload: Mapped[SecretBytes] = EncryptedBytesField(default=b"")
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        account: Account,
        site: str,
        is_shared: bool,
        is_read_only: bool,
    ) -> "StoredBrowserSession":
        site = site.strip().lower()
        if len(site) > SITE_MAX_LENGTH or not SITE_RE.match(site):
            raise BrowserSiteInvalidError(site)
        profile = cls(
            account_id=account.id, site=site, is_shared=is_shared, is_read_only=is_read_only
        )
        async with profile._changing(session):
            session.add(profile)
        return profile

    async def update(self, *, is_shared: bool, is_read_only: bool) -> None:
        async with self._changing(self.session):
            self.is_shared = is_shared
            self.is_read_only = is_read_only

    @asynccontextmanager
    async def _changing(self, session: AsyncSession):
        """A block that writes the profile in a savepoint. The unique indexes
        decide a clash, so two calls at once get the same answer as two calls
        in a row. The block makes its change inside itself: a savepoint flushes
        the pending changes when it opens, outside its own rollback."""
        # A new profile has no id until the savepoint flushes it.
        profile_id, account_id, site = self.id, self.account_id, self.site
        try:
            async with session.begin_nested():
                yield
        except IntegrityError as error:
            if await session.scalar(
                select(StoredBrowserSession.id).where(
                    StoredBrowserSession.is_active,
                    StoredBrowserSession.id.is_distinct_from(profile_id),
                    StoredBrowserSession.account_id == account_id,
                    StoredBrowserSession.site == site,
                )
            ):
                raise BrowserProfileExistsError(site) from error
            owner = await session.scalar(
                select(Account.username)
                .join(StoredBrowserSession, StoredBrowserSession.account_id == Account.id)
                .where(
                    StoredBrowserSession.is_active,
                    StoredBrowserSession.is_shared,
                    StoredBrowserSession.site == site,
                )
            )
            raise BrowserProfileSharedError(site, owner) from error

    @classmethod
    async def lookup(
        cls, session: AsyncSession, *, account_id: str, host: str
    ) -> "StoredBrowserSession | None":
        """The profile that serves ``host`` for the account: its own profile
        first, in any state, else the shared one. When two sites fit, the longest
        wins. The payload stays unloaded until a borrow reads it."""
        labels = host.lower().split(".")
        sites = [".".join(labels[index:]) for index in range(len(labels))]
        is_own = cls.account_id == account_id
        return await session.scalar(
            select(cls)
            .options(defer(cls.payload))
            .where(cls.is_active, cls.site.in_(sites), or_(is_own, cls.is_shared))
            .order_by(is_own.desc(), func.length(cls.site).desc())
            .limit(1)
        )

    @classmethod
    async def list_for_account(
        cls, session: AsyncSession, account: Account
    ) -> list[tuple["StoredBrowserSession", str]]:
        """The account's own profiles and the shared profiles of other people,
        each with its owner's username. Another person's private profile is in
        no list."""
        return list(
            (
                await session.execute(
                    select(cls, Account.username)
                    .join(Account, cls.account_id == Account.id)
                    .options(defer(cls.payload))
                    .where(cls.is_active, or_(cls.account_id == account.id, cls.is_shared))
                    .order_by(cls.site, cls.created_at)
                )
            ).all()
        )

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, profile_id: str, account: Account
    ) -> "StoredBrowserSession":
        """The account's own profile or a shared one. Another person's private
        profile does not exist for the account."""
        profile = await session.scalar(
            select(cls)
            .options(defer(cls.payload))
            .where(
                cls.id == profile_id,
                cls.is_active,
                or_(cls.account_id == account.id, cls.is_shared),
            )
        )
        if not profile:
            raise ObjectNotFound("browser profile", {"id": profile_id})
        return profile

    @classmethod
    async def get_for_owner(
        cls, session: AsyncSession, profile_id: str, account: Account
    ) -> "StoredBrowserSession":
        """The account's own profile. Another person's private profile does not
        exist for the account; another person's shared one is refused."""
        profile = await cls.get_for_account(session, profile_id, account)
        if profile.account_id != account.id:
            raise PermissionDenied(
                f"Only the owner of the browser profile for {profile.site!r} can change it."
            )
        return profile

    async def mark_stale(self) -> None:
        self.status = BrowserSessionStatus.STALE.value
        await self.session.flush()

    async def mark_used(self) -> None:
        self.last_used_at = Base.utc_now()
        await self.session.flush()

    async def store_payload(
        self, payload: bytes, *, payload_format: BrowserSessionPayloadFormat
    ) -> None:
        # A delete can land while a borrow or a sign-in window holds this row.
        # The locked read sees it, so a deleted profile never gets a login back.
        await self.session.refresh(self, ["deleted_at"], with_for_update=True)
        if self.is_active:
            self.payload = payload  # type: ignore[assignment] — the column takes plaintext in, hands SecretBytes back
            self.payload_format = payload_format.value
            self.status = BrowserSessionStatus.READY.value
            self.last_refreshed_at = Base.utc_now()
            await self.session.flush()
            # Assignment holds the plaintext; a read must always hand back the
            # encrypted column's SecretBytes, so reload the column now — an
            # expired attribute can't lazy-load under the async session.
            await self.session.refresh(self, ["payload"])

    async def delete(self) -> None:
        """Mark the profile deleted and drop its login and the agents allowed on it. The
        row stays."""
        self.deleted_at = Base.utc_now()
        self.payload = b""  # type: ignore[assignment] — the column takes plaintext in, hands SecretBytes back
        await self.session.execute(
            delete(BrowserPermission).where(BrowserPermission.profile_id == self.id)
        )
        await self.session.flush()


class BrowserPermission(Base, Uuid7Pk):
    """A person's leave for an agent to use one browser profile in their chats. A
    conversation with no saved agent has no agent: its Bot answers it."""

    __tablename__ = "browser_permissions"
    __table_args__ = (
        Index(
            "browser_permissions_key",
            "account_id",
            "profile_id",
            "agent_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    profile_id: Mapped[str] = mapped_column(ForeignKey("browser_sessions.id", ondelete="CASCADE"))
    # An agent is soft-deleted, so its permission stays. The delete ends its chats, and
    # no list shows the permission.
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def allow(
        cls, session: AsyncSession, *, account: Account, profile_id: str, agent_id: str | None
    ) -> None:
        """Allow the agent on the profile for the account. A second call changes nothing."""
        await session.execute(
            insert(cls)
            .values(id=uuid7_str(), account_id=account.id, profile_id=profile_id, agent_id=agent_id)
            .on_conflict_do_nothing()
        )

    @classmethod
    async def exists(
        cls, session: AsyncSession, *, account: Account, profile_id: str, agent_id: str | None
    ) -> bool:
        return bool(
            await session.scalar(
                select(cls.id).where(
                    cls.account_id == account.id,
                    cls.profile_id == profile_id,
                    cls.agent_id.is_not_distinct_from(agent_id),
                )
            )
        )

    @classmethod
    async def list_for_account(
        cls, session: AsyncSession, account: Account
    ) -> list[tuple["BrowserPermission", str | None]]:
        """The account's permissions, each with the name of its agent, or None for
        the Bot. A permission of a deleted agent is in no list."""
        return list(
            (
                await session.execute(
                    select(cls, Agent.name)
                    .outerjoin(Agent, cls.agent_id == Agent.id)
                    .where(
                        cls.account_id == account.id,
                        or_(cls.agent_id.is_(None), Agent.is_active),
                    )
                    .order_by(cls.created_at)
                )
            ).all()
        )

    @classmethod
    async def remove(
        cls, session: AsyncSession, *, account: Account, profile_id: str, permission_id: str
    ) -> None:
        """Remove a permission of the account. Another person's permission does not exist."""
        removed = await session.scalar(
            delete(cls)
            .where(
                cls.id == permission_id,
                cls.profile_id == profile_id,
                cls.account_id == account.id,
            )
            .returning(cls.id)
        )
        if not removed:
            raise ObjectNotFound("browser permission", {"id": permission_id})
