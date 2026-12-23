import hashlib
import hmac
from datetime import datetime, timedelta
from secrets import token_urlsafe
from typing import TYPE_CHECKING

from drukbox_sdk import Issuer, SandboxHost
from sqlalchemy import (
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, contains_eager, mapped_column, relationship, selectinload

from druks.core.models import Uuid7Pk
from druks.database import get_session
from druks.durable.models import Run
from druks.mcp.constants import BEARER_HEADER, BEARER_PREFIX
from druks.models import Base
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import Machine, get_settings

from .constants import SANDBOX_HOST_LEASE_SECONDS
from .exceptions import IdentityDenied

if TYPE_CHECKING:
    from .datastructures import SandboxSecret

# The lifetime the exchange gives an answer without expires_at. A
# subscription answer always carries one. Nothing polls on it.
_ISSUER_REFRESH = "1h"
# A pasted value never expires, so the exchange fetches it again on this
# cadence: a new paste reaches a running box within it.
_STATIC_REFRESH = "5m"


class SecretRef(Base):
    """One secret a box holds as a placeholder: the vault row the issuer
    answers from, under the box's name for it."""

    __tablename__ = "sandbox_secret_refs"

    identity_id: Mapped[str] = mapped_column(
        ForeignKey("sandbox_identities.id", ondelete="CASCADE"), primary_key=True
    )
    # The Drukbox catalog name: the key of the box's secret and its variable.
    name: Mapped[str] = mapped_column(primary_key=True)
    # Indexed for the refresh that finds the sandboxes of a changed row.
    secret_id: Mapped[str] = mapped_column(ForeignKey("vault.id", ondelete="CASCADE"), index=True)
    # What the one token covers, such as repos. Empty for a subscription.
    resources: Mapped[list[str]] = mapped_column(JSONB, default=list)
    # The host the box's placeholder is swapped at, for a custom entry such
    # as an MCP server, or ``github.com`` for Drukbox's GitHub service. Empty
    # for a Drukbox catalog entry.
    host: Mapped[str] = mapped_column(default="")
    # The fingerprint of the vault row at the issuer's last answer to the box. None
    # before the first fetch.
    fingerprint: Mapped[str | None]

    identity: Mapped["SandboxIdentity"] = relationship(back_populates="secret_refs", lazy="raise")
    secret: Mapped[VaultSecret] = relationship(lazy="selectin")

    @classmethod
    def from_secret(cls, secret: "SandboxSecret") -> "SecretRef":
        return cls(
            name=secret.name,
            secret_id=secret.secret_id,
            resources=list(secret.resources),
            host=secret.host,
        )

    @property
    def key(self) -> tuple[str, str, tuple[str, ...], str]:
        # One token covers a set of resources, so their order says nothing.
        return (self.name, self.secret_id, tuple(sorted(self.resources or ())), self.host or "")

    @property
    def is_stale(self) -> bool:
        """The vault row changed after the issuer's last answer to the box."""
        return self.fingerprint != self.secret.get_fingerprint()

    async def record_fingerprint(self, fingerprint: str) -> None:
        """Record the fingerprint of the vault row that the issuer answered the box
        from, with a value or with a refusal. It commits on its own, so the error
        response of a refusal does not roll it back."""
        if self.fingerprint != fingerprint:
            self.fingerprint = fingerprint
            await self.session.commit()


class IssuedSandboxSecret(Base, Uuid7Pk):
    """What a box got for one of its secrets at one time: the facts of the value, never
    the value, or the reason that it got none. A fetch that gets the same as the one
    before adds no row, so the rows of a secret are its changes in order."""

    __tablename__ = "sandbox_issued_secrets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["identity_id", "name"],
            ["sandbox_secret_refs.identity_id", "sandbox_secret_refs.name"],
            ondelete="CASCADE",
        ),
        Index("ix_sandbox_issued_secrets_ref", "identity_id", "name"),
    )

    identity_id: Mapped[str]
    name: Mapped[str]
    # For a refusal, when Druks refused.
    issued_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    # A digest of the value under the installation's key. Two boxes that got the same
    # value have the same one, and it says nothing about the value without the key.
    fingerprint: Mapped[str] = mapped_column(default="")
    expires_at: Mapped[datetime | None]
    # The audience of the vault row that keeps the token, and when that row was written.
    # A token minted for a GitHub App installation names the installation there. Empty
    # for a value that the vault does not keep as a token.
    audience: Mapped[str] = mapped_column(default="")
    minted_at: Mapped[datetime | None]
    # Why the box got no value.
    error: Mapped[str] = mapped_column(default="")

    secret_ref: Mapped[SecretRef] = relationship(viewonly=True, lazy="raise")

    @classmethod
    async def record(
        cls,
        session: AsyncSession,
        identity_id: str,
        name: str,
        *,
        value: str = "",
        expires_at: datetime | None = None,
        error: str = "",
    ) -> None:
        """Record what the box got, when it differs from the last row of the secret. It
        commits on its own, so the error response of a refusal does not roll it back."""
        fingerprint = ""
        if value:
            key = get_settings().secrets_key.get_secret_value().encode()
            fingerprint = hmac.new(key, value.encode(), hashlib.sha256).hexdigest()
        last = await session.scalar(
            select(cls)
            .where(cls.identity_id == identity_id, cls.name == name)
            .order_by(cls.id.desc())
            .limit(1)
        )
        if not last or (last.fingerprint, last.expires_at, last.error) != (
            fingerprint,
            expires_at,
            error,
        ):
            issued_secret = cls(
                identity_id=identity_id,
                name=name,
                fingerprint=fingerprint,
                expires_at=expires_at,
                error=error,
            )
            if expires_at and (
                vault_row := await VaultSecret.get_for_token(session, value, expires_at)
            ):
                issued_secret.audience = vault_row.audience
                issued_secret.minted_at = vault_row.updated_at
            session.add(issued_secret)
            await session.commit()

    @classmethod
    async def list_for_run(cls, session: AsyncSession, run_id: str) -> list["IssuedSandboxSecret"]:
        """What the boxes of the run got, oldest first, each with its secret ref and the
        box that holds it. A row stays after its box is gone."""
        rows = await session.scalars(
            select(cls)
            .join(cls.secret_ref)
            .join(SecretRef.identity)
            .options(contains_eager(cls.secret_ref).contains_eager(SecretRef.identity))
            .where(SandboxIdentity.run_id == run_id)
            .order_by(cls.id)
        )
        return list(rows)


class SandboxIdentity(Base, Uuid7Pk):
    """One account's box at the issuer, with an optional run.

    The row stores the bearer hash. Only the box's issuer headers hold the bearer.
    """

    __tablename__ = "sandbox_identities"

    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("durable_runs.id", ondelete="CASCADE"), default=None
    )
    run: Mapped[Run | None] = relationship(lazy="raise")
    scoped_to: Mapped[str]
    # Bound once Drukbox returns the box. One box holds one identity.
    host_id: Mapped[str | None] = mapped_column(unique=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    secret_refs: Mapped[list[SecretRef]] = relationship(
        back_populates="identity", cascade="all, delete-orphan", lazy="selectin"
    )
    # The secrets hash of the agent config that created the box. Drukbox binds a pasted
    # key's entries at creation, so another hash needs another box.
    secrets_hash: Mapped[str]

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        account_id: str,
        run_id: str | None,
        scoped_to: str,
        secret_refs: list[SecretRef],
        secrets_hash: str,
    ) -> tuple["SandboxIdentity", dict[str, Issuer]]:
        """The committed identity and the issuer entries for its box. Committed
        before the box exists: Drukbox fetches an issuer during provisioning."""
        bearer = token_urlsafe(32)
        now = Base.utc_now()
        identity = cls(
            account_id=account_id,
            run_id=run_id,
            scoped_to=scoped_to,
            secret_refs=[
                SecretRef(
                    name=ref.name,
                    secret_id=ref.secret_id,
                    resources=list(ref.resources or ()),
                    host=ref.host or "",
                )
                for ref in secret_refs
            ],
            secrets_hash=secrets_hash,
            token_hash=hashlib.sha256(bearer.encode()).digest(),
            created_at=now,
            # The box lease bounds the identity: a box never outlives it.
            expires_at=now + timedelta(seconds=SANDBOX_HOST_LEASE_SECONDS),
        )
        session.add(identity)
        await session.commit()
        issuer_url = get_settings().sandbox.issuer_url.rstrip("/")
        entries = {}
        for ref in secret_refs:
            secret = await session.get(VaultSecret, ref.secret_id)
            # A custom entry names its host, variable, and header; a catalog
            # entry leaves those to Drukbox.
            fields = {}
            if ref.host:
                # A header row stores the verbatim header value, and the card of a service
                # sends its key with the header and the word that the service gives. Any
                # other row is a raw token that the header frames at egress.
                header, prefix = secret.get_auth(ref.name)
                fields = {
                    "host": ref.host,
                    "auth_variable": ref.name.upper(),
                    "auth_header": header or BEARER_HEADER,
                    "auth_prefix": f"{prefix} " if prefix else ("" if header else BEARER_PREFIX),
                }
            entries[ref.name] = Issuer(
                url=f"{issuer_url}/api/secrets/{identity.id}/{ref.name}",
                headers={"Authorization": f"Bearer {bearer}"},
                refresh=_STATIC_REFRESH if secret.kind == SecretKind.STATIC else _ISSUER_REFRESH,
                **fields,
            )
        return identity, entries

    @classmethod
    async def lookup(
        cls,
        session: AsyncSession,
        *,
        account_id: str,
        run_id: str | None,
        scoped_to: str,
        secret_refs: list[SecretRef] | None = None,
        secrets_hash: str | None = None,
    ) -> "SandboxIdentity | None":
        """Find a live box for this account, run, and scope.

        Omit secret_refs and secrets_hash to accept the box's current secrets.
        """
        rows = await session.scalars(
            select(cls)
            .options(selectinload(cls.run))
            .where(
                cls.account_id == account_id,
                cls.run_id == run_id,
                cls.scoped_to == scoped_to,
                cls.host_id.is_not(None),
                cls.revoked_at.is_(None),
            )
            .order_by(cls.id.desc())
        )
        wanted = {ref.key for ref in secret_refs} if secret_refs is not None else None
        return next(
            (
                row
                for row in rows
                if row.is_live
                and (not row.run or row.run.is_active)
                and (wanted is None or {ref.key for ref in row.secret_refs} == wanted)
                and (secrets_hash is None or row.secrets_hash == secrets_hash)
            ),
            None,
        )

    @classmethod
    async def authenticate(
        cls, session: AsyncSession, identity_id: str, bearer: str, name: str
    ) -> "SandboxIdentity":
        """Authenticate a live identity and its named secret.

        A run-bound identity also requires an active run.
        """
        identity = await session.scalar(
            select(cls)
            .options(selectinload(cls.run), selectinload(cls.secret_refs))
            .where(cls.id == identity_id)
            .execution_options(populate_existing=True)
        )
        if (
            identity
            and hmac.compare_digest(hashlib.sha256(bearer.encode()).digest(), identity.token_hash)
            and identity.is_live
            and (not identity.run or identity.run.is_active)
        ):
            identity.get_secret_ref(name)
            return identity
        raise IdentityDenied(f"no live identity {identity_id} for a fetch of {name}")

    def get_secret_ref(self, name: str) -> SecretRef:
        """The secret the box holds under a Drukbox name, or IdentityDenied."""
        for ref in self.secret_refs:
            if ref.name == name:
                return ref
        raise IdentityDenied(f"identity {self.id} holds no secret {name}")

    @property
    def is_live(self) -> bool:
        return not self.revoked_at and self.expires_at > Base.utc_now()

    async def bind(self, host_id: str, *, lease_seconds: int = SANDBOX_HOST_LEASE_SECONDS) -> None:
        self.host_id = host_id
        # The box lease starts now, after any wait for a slot.
        self.expires_at = Base.utc_now() + timedelta(seconds=lease_seconds)
        await self.session.commit()
        # Drukbox fetches from the issuer while it makes the box, when no refresh can
        # name the box yet. A vault row that changed since that fetch is refreshed now,
        # after the commit, so a change from here on finds the box by its host.
        fetched = await self.session.scalars(
            select(SecretRef)
            .where(SecretRef.identity_id == self.id, SecretRef.fingerprint.is_not(None))
            .execution_options(populate_existing=True)
        )
        for ref in fetched:
            await self.session.refresh(ref.secret)
            if ref.is_stale:
                await ref.secret.refresh_sandbox_secrets()
        await self.session.commit()

    async def revoke(self) -> None:
        # A second revoke keeps the first stamp.
        self.revoked_at = self.revoked_at or Base.utc_now()
        await self.session.commit()

    @classmethod
    async def list_orphans(cls, session: AsyncSession) -> list["SandboxIdentity"]:
        """The identities of boxes whose run ended: bound, inside their lease, not revoked."""
        rows = await session.scalars(
            select(cls)
            .options(selectinload(cls.run))
            .where(
                cls.run_id.is_not(None),
                cls.host_id.is_not(None),
                cls.revoked_at.is_(None),
                cls.expires_at > Base.utc_now(),
            )
        )
        return [identity for identity in rows if identity.run and not identity.run.is_active]

    @classmethod
    async def set_expiry_for_host(cls, engine, host_id: str, expires_at: datetime) -> None:
        async with get_session(engine) as session:
            await session.execute(
                update(cls)
                .where(cls.host_id == host_id, cls.revoked_at.is_(None))
                .values(expires_at=expires_at)
            )
            await session.commit()

    @classmethod
    async def revoke_for_host(cls, engine, host_id: str) -> None:
        # Own transaction: a box release can run outside a step session.
        async with get_session(engine) as session:
            await session.execute(
                update(cls)
                .where(cls.host_id == host_id, cls.revoked_at.is_(None))
                .values(revoked_at=Base.utc_now())
            )
            await session.commit()

    @classmethod
    async def list_for_secret(
        cls, session: AsyncSession, secret_id: str, *, only_stale: bool = False
    ) -> list[tuple[str, str]]:
        """The host id and the entry name of each live box that holds the secret.
        ``only_stale`` keeps the boxes that hold an older value than the vault row.
        A box whose run ended is not one: the issuer denies it every fetch."""
        rows = await session.scalars(
            select(cls)
            .options(selectinload(cls.run))
            .join(cls.secret_refs)
            .where(
                SecretRef.secret_id == secret_id,
                cls.host_id.is_not(None),
                cls.revoked_at.is_(None),
            )
            .distinct()
        )
        return [
            (row.host_id, ref.name)
            for row in rows
            if row.is_live and (not row.run or row.run.is_active)
            for ref in row.secret_refs
            if ref.secret_id == secret_id and (not only_stale or ref.is_stale)
        ]


class SandboxBox(Base, Uuid7Pk):
    """One box that Drukbox made for Druks: its machine and how long it ran. Drukbox
    forgets a host when the host goes away, and a box can have no identity, so this row
    is the only record of a box's lifetime."""

    __tablename__ = "sandbox_boxes"
    # When a box ended: its release, or else its expiry. The usage of the installation reads
    # the boxes that ended in a window.
    __table_args__ = (Index("sandbox_boxes_end_idx", text("coalesce(ended_at, expires_at)")),)

    host_id: Mapped[str] = mapped_column(unique=True)
    # A deleted run leaves the box's usage.
    run_id: Mapped[str | None] = mapped_column(ForeignKey("durable_runs.id", ondelete="SET NULL"))
    # The machine as Druks sent it to Drukbox. The name is its key in [sandbox.machines],
    # and empty for a box whose sandbox names only a provider.
    machine: Mapped[str]
    # The provider that Drukbox ran the box on. Drukbox picks one when Druks names none.
    provider: Mapped[str]
    instance_type: Mapped[str]
    cpu: Mapped[int | None]
    memory_gb: Mapped[int | None]
    started_at: Mapped[datetime]
    # The lease that Drukbox stored. Drukbox can cap it below the lease that Druks asked for.
    expires_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]

    @classmethod
    async def start(
        cls,
        session: AsyncSession,
        host: SandboxHost,
        *,
        run_id: str | None,
        machine: Machine,
        started_at: datetime,
    ) -> None:
        """Record a box that Drukbox returned, from the time that Druks asked for it. A
        retry that gets the same box back keeps the first row. A workflow that is not a
        run, such as Chat's delivery, gives no run."""
        await session.execute(
            pg_insert(cls)
            .values(
                host_id=host.id,
                run_id=select(Run.id).where(Run.id == run_id).scalar_subquery(),
                machine=machine.name,
                provider=host.provider,
                instance_type=machine.instance_type,
                cpu=machine.cpu,
                memory_gb=machine.memory_gb,
                started_at=started_at,
                expires_at=datetime.fromisoformat(host.expires_at),
            )
            .on_conflict_do_nothing(index_elements=["host_id"])
        )
        await session.commit()

    @classmethod
    async def set_expiry(cls, session: AsyncSession, host: SandboxHost) -> None:
        """Move the expiry of a box that has not ended to the lease that Drukbox renewed."""
        await session.execute(
            update(cls)
            .where(cls.host_id == host.id, cls.ended_at.is_(None))
            .values(expires_at=datetime.fromisoformat(host.expires_at))
        )
        await session.commit()

    @classmethod
    async def end(cls, session: AsyncSession, host_id: str) -> None:
        """End the box now, or at its expiry if that is earlier: Drukbox reaps a box at
        the end of its lease, and Druks can release it later. A second end keeps the first."""
        await session.execute(
            update(cls)
            .where(cls.host_id == host_id, cls.ended_at.is_(None))
            .values(ended_at=func.least(Base.utc_now(), cls.expires_at))
        )
        await session.commit()
