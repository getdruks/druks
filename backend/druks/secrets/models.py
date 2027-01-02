import hashlib
import hmac
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, ForeignKey, Index, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy_encrypted_field import EncryptedJsonField
from uuid_utils import uuid7

from druks.core.models import Uuid7Pk
from druks.database import get_session
from druks.locks import lock
from druks.models import Base
from druks.registry import service_registry
from druks.sandbox.constants import REFRESH_SANDBOX_SECRETS_WORKFLOW
from druks.secrets.constants import REVOKE_GRANT_WORKFLOW, TOKEN_MIN_TTL_SECONDS
from druks.secrets.datastructures import Audience
from druks.secrets.enums import IdentityStatus, SecretKind
from druks.secrets.exceptions import SecretRevokedError
from druks.settings import get_settings
from druks.signals import publish

if TYPE_CHECKING:
    from druks.accounts.models import Account

logger = logging.getLogger(__name__)


class VaultSecret(Base, Uuid7Pk):
    """A pasted value, an OAuth connection, a GitHub App key, an MCP server's OAuth client,
    a subscription, or a chat channel's connection, such as the WAHA session of a linked
    WhatsApp number."""

    __tablename__ = "vault"
    __table_args__ = (
        # An account can hold many OAuth connections and linked sessions at one audience.
        Index(
            "ix_vault_one_per_audience",
            "kind",
            "audience",
            "account_id",
            "header",
            unique=True,
            postgresql_where=text("kind NOT IN ('oauth', 'session')"),
            postgresql_nulls_not_distinct=True,
        ),
        # A service holds at most one grant of its own.
        Index(
            "ix_vault_one_service_grant",
            "audience",
            unique=True,
            postgresql_where=text("kind = 'oauth' AND account_id IS NULL AND revoked_at IS NULL"),
        ),
        # An app holds at most one live MCP connection.
        Index(
            "ix_vault_one_mcp_connection",
            text("(identity ->> 'app')"),
            unique=True,
            postgresql_where=text(
                "kind = 'session' AND audience = 'service:mcp' AND revoked_at IS NULL"
            ),
        ),
    )

    kind: Mapped[str]
    # Empty for the appliance's own.
    account_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    account: Mapped["Account | None"] = relationship(lazy="joined")
    # What the secret authenticates at: a provider, a service, or an MCP server.
    audience: Mapped[str]
    # The request header the value goes in. Empty when the catalog decides.
    header: Mapped[str] = mapped_column(default="")
    secrets = EncryptedJsonField()
    # Non-secret facts: the App slug, the subscription's email.
    identity: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Who pasted a static value. The id lives in ``identity``, so this only reads.
    pasted_by: Mapped["Account | None"] = relationship(
        primaryjoin="foreign(VaultSecret.identity)['pasted_by'].astext == Account.id",
        viewonly=True,
        lazy="joined",
    )
    identity_status: Mapped[str | None]
    identity_error: Mapped[str | None]
    # What the provider granted, for an OAuth connection.
    scopes: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    # The names of the apps and of the Workflow files that the person lets run on this
    # sign-in.
    apps: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    # When the value came in. A refresh of its token does not move it.
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    expires_at: Mapped[datetime | None]
    # A refresh moves expires_at. Only a new sign-in moves this.
    refresh_token_expires_at: Mapped[datetime | None]
    # Only a subscription rotation sets it.
    last_refreshed_at: Mapped[datetime | None]
    # Revoking is a state, never a deletion: the facts stay, the secrets go.
    revoked_at: Mapped[datetime | None]
    revoked_reason: Mapped[str] = mapped_column(default="")

    @classmethod
    async def reload(cls, session: AsyncSession, secret_id: str) -> "VaultSecret | None":
        """The live row, read past the identity map, so a refresher never
        presents a token that a peer already rotated."""
        return await session.scalar(
            select(cls)
            .where(cls.id == secret_id, cls.revoked_at.is_(None))
            .execution_options(populate_existing=True)
        )

    @classmethod
    async def lookup(
        cls,
        session: AsyncSession,
        kind: SecretKind,
        audience: str,
        account_id: str | None = None,
        header: str = "",
    ) -> "VaultSecret | None":
        """The live row of a kind that keeps one per audience, account, and header."""
        return await session.scalar(
            select(cls).where(
                cls.kind == kind,
                cls.audience == audience,
                cls.account_id == account_id,
                cls.header == header,
                cls.revoked_at.is_(None),
            )
        )

    @classmethod
    async def list_keys(cls, session: AsyncSession) -> list["VaultSecret"]:
        """The installation's provider API keys."""
        return await cls._list(session, SecretKind.STATIC, cls.audience.startswith("provider:"))

    @classmethod
    async def list_tokens(
        cls, session: AsyncSession, audience: str | None = None
    ) -> list["VaultSecret"]:
        """The MCP bearer tokens and secret headers: one server's, or every server's."""
        clause = cls.audience == audience if audience else cls.audience.startswith("mcp:")
        return await cls._list(session, SecretKind.STATIC, clause)

    @classmethod
    async def list_installation_tokens(cls, session: AsyncSession) -> list["VaultSecret"]:
        """The MCP bearers and secret headers the installation holds."""
        return await cls._list(
            session, SecretKind.STATIC, cls.audience.startswith("mcp:"), cls.account_id.is_(None)
        )

    @classmethod
    async def list_secret_headers(
        cls, session: AsyncSession, audience: str, account_id: str | None
    ) -> list["VaultSecret"]:
        """One account's secret headers at one MCP server; None reads the shared ones."""
        return await cls._list(
            session, SecretKind.STATIC, cls.audience == audience, cls.account_id == account_id
        )

    @classmethod
    async def list_subscriptions(
        cls,
        session: AsyncSession,
        audience: str | None = None,
        *,
        account_id: str | None = None,
        include_revoked: bool = False,
    ) -> list["VaultSecret"]:
        """The provider subscriptions: at one provider, of one account, or all.
        ``include_revoked`` adds provider revocations, never a Disconnect."""
        clauses = []
        if audience:
            clauses.append(cls.audience == audience)
        if account_id:
            clauses.append(cls.account_id == account_id)
        if include_revoked:
            clauses.append(cls.revoked_reason != "user")
        return await cls._list(
            session, SecretKind.SUBSCRIPTION, *clauses, include_revoked=include_revoked
        )

    @classmethod
    async def _list(
        cls,
        session: AsyncSession,
        kind: SecretKind,
        *clauses: ColumnElement[bool],
        include_revoked: bool = False,
    ) -> list["VaultSecret"]:
        query = select(cls).where(cls.kind == kind, *clauses)
        if not include_revoked:
            query = query.where(cls.revoked_at.is_(None))
        return list(await session.scalars(query.order_by(cls.audience, cls.id)))

    @classmethod
    async def store(
        cls,
        session: AsyncSession,
        kind: SecretKind,
        audience: str,
        *,
        secrets: dict,
        identity: dict | None = None,
        account_id: str | None = None,
        header: str = "",
        scopes: list[str] | None = None,
        expires_at: datetime | None = None,
        refresh_token_expires_at: datetime | None = None,
    ) -> "VaultSecret":
        """Store the one row per audience, account, and header. A second store
        replaces the first and revives a revoked row. A new value reaches the
        sandboxes that hold the row; a new row is in no sandbox yet."""
        row = await session.scalar(
            select(cls).where(
                cls.kind == kind,
                cls.audience == audience,
                cls.account_id == account_id,
                cls.header == header,
            )
        )
        if not row:
            row = cls(kind=kind, audience=audience, account_id=account_id, header=header)
            session.add(row)
        elif row.secrets != secrets:
            await row.refresh_sandbox_secrets()
        row.secrets = secrets
        row.identity = identity or {}
        row.scopes = scopes or []
        row.expires_at = expires_at
        row.refresh_token_expires_at = refresh_token_expires_at
        row.last_refreshed_at = None
        row.revoked_at = None
        row.revoked_reason = ""
        row.updated_at = Base.utc_now()
        await session.flush()
        return row

    @classmethod
    async def get_token(
        cls, session: AsyncSession, audience: str, *, min_ttl_seconds: float = TOKEN_MIN_TTL_SECONDS
    ) -> tuple[str, datetime] | None:
        """The token kept at ``audience`` and its expiry, while it has more than
        ``min_ttl_seconds`` left. Read past the identity map, so a token that a peer
        minted since serves."""
        row = await session.scalar(
            select(cls)
            .where(
                cls.kind == SecretKind.STATIC, cls.audience == audience, cls.revoked_at.is_(None)
            )
            .execution_options(populate_existing=True)
        )
        if row and row.expires_at > Base.utc_now() + timedelta(seconds=min_ttl_seconds):
            return row.secrets["value"], row.expires_at
        return

    @classmethod
    async def get_for_token(
        cls, session: AsyncSession, token: str, expires_at: datetime
    ) -> "VaultSecret | None":
        """The row that keeps ``token``. A token is kept with its expiry, so the expiry
        narrows the read to the rows worth opening."""
        rows = await session.scalars(
            select(cls).where(
                cls.kind == SecretKind.STATIC,
                cls.expires_at == expires_at,
                cls.revoked_at.is_(None),
            )
        )
        return next((row for row in rows if row.secrets["value"] == token), None)

    @classmethod
    async def get_or_mint_token(
        cls,
        session: AsyncSession,
        audience: str,
        *,
        on_miss: Callable[[], Awaitable[tuple[str, datetime | None]]],
        min_ttl_seconds: float = TOKEN_MIN_TTL_SECONDS,
    ) -> tuple[str, datetime | None]:
        """The token kept at ``audience`` while it has more than ``min_ttl_seconds`` left,
        else a fresh one from ``on_miss``, kept with its expiry. A token without an expiry
        is not kept. A fresh token that lasts less is the longest the provider gives, so
        it serves, with a warning."""
        if kept_token := await cls.get_token(session, audience, min_ttl_seconds=min_ttl_seconds):
            return kept_token
        # Callers that miss together mint once: a waiter reads the row the holder kept.
        async with lock(audience):
            if kept_token := await cls.get_token(
                session, audience, min_ttl_seconds=min_ttl_seconds
            ):
                return kept_token
            token, expires_at = await on_miss()
            if expires_at:
                lifetime = (expires_at - Base.utc_now()).total_seconds()
                if lifetime < min_ttl_seconds:
                    logger.warning(
                        "%s: the fresh token lasts %d seconds, under the %d asked; serving it",
                        audience,
                        lifetime,
                        min_ttl_seconds,
                    )
                # Callers in other sessions read the row, and a later rollback of the
                # enclosing transaction must not lose it, so this commits on its own.
                async with get_session(session.bind) as own_session:
                    await cls.store(
                        own_session,
                        SecretKind.STATIC,
                        audience,
                        secrets={"value": token},
                        expires_at=expires_at,
                    )
                    await own_session.commit()
        return token, expires_at

    @classmethod
    async def revoke_tokens(cls, session: AsyncSession, audience: str) -> None:
        """Revoke the tokens kept at ``audience`` and under it: a connection's token
        and its scope variants."""
        await session.execute(
            update(cls)
            .where(
                cls.kind == SecretKind.STATIC,
                or_(cls.audience == audience, cls.audience.startswith(audience + "/")),
                cls.revoked_at.is_(None),
            )
            .values(revoked_at=Base.utc_now(), secrets={})
        )

    @classmethod
    async def paste(
        cls,
        session: AsyncSession,
        audience: str,
        value: str,
        *,
        pasted_by: "Account",
        header: str = "",
        identity: dict[str, object] | None = None,
    ) -> "VaultSecret":
        """Store a value the operator pasted for an audience, who pasted it, and the
        non-secret facts in ``identity`` that go with it."""
        row = await cls.store(
            session,
            SecretKind.STATIC,
            audience,
            secrets={"value": value},
            identity={**(identity or {}), "pasted_by": pasted_by.id},
            header=header,
        )
        row.pasted_by = pasted_by
        return row

    @classmethod
    async def connect(
        cls,
        session: AsyncSession,
        audience: str,
        *,
        account_id: str | None,
        refresh_token: str,
        scopes: list[str] | None,
        identity: dict | None = None,
        identity_status: IdentityStatus | None = None,
        identity_error: str | None = None,
        secrets: dict | None = None,
    ) -> "VaultSecret":
        """A new OAuth connection. ``secrets`` holds the client it refreshes
        through, when the consent registered one."""
        row = cls(
            kind=SecretKind.OAUTH,
            audience=audience,
            account_id=account_id,
            secrets={**(secrets or {}), "refresh_token": refresh_token},
            scopes=scopes,
            identity=identity or {},
            identity_status=identity_status,
            identity_error=identity_error,
        )
        session.add(row)
        await session.flush()
        return row

    async def reconnect(
        self,
        *,
        refresh_token: str,
        scopes: list[str] | None,
        identity: dict,
        identity_status: IdentityStatus | None = None,
        identity_error: str | None = None,
        secrets: dict | None = None,
    ) -> None:
        """A fresh consent on a live or revoked connection. The stored client
        stays unless the consent registered a new one."""
        await self.refresh_sandbox_secrets()
        kept_secrets = secrets or {
            key: value
            for key, value in self.secrets.items()
            if key not in ("refresh_token", "revocation")
        }
        self.secrets = {**kept_secrets, "refresh_token": refresh_token}
        self.scopes = scopes
        self.identity = identity
        self.identity_status = identity_status
        self.identity_error = identity_error
        self.updated_at = Base.utc_now()
        self.revoked_at = None
        self.revoked_reason = ""
        await self.session.flush()

    @classmethod
    async def get_service_grant(cls, session: AsyncSession, audience: str) -> "VaultSecret | None":
        """The live grant the service itself holds at an audience: its installed app's."""
        return await session.scalar(
            select(cls).where(
                cls.kind == SecretKind.OAUTH,
                cls.audience == audience,
                cls.account_id.is_(None),
                cls.revoked_at.is_(None),
            )
        )

    @classmethod
    async def get_owner_id(cls, session: AsyncSession, authority: str, subject: str) -> str | None:
        """The account holding a live grant for this provider user. A shared grant
        has no account, and two owning accounts match none."""
        owners = set(
            await session.scalars(
                select(cls.account_id).where(
                    cls.account_id.is_not(None),
                    cls.revoked_at.is_(None),
                    cls.identity["authority"].astext == authority,
                    cls.identity["subject"].astext == subject,
                )
            )
        )
        if len(owners) == 1:
            return owners.pop()
        if owners:
            logger.warning("A provider user at %s has grants under multiple accounts.", authority)
        return

    @classmethod
    async def list_connections(cls, session: AsyncSession, audience: str) -> list["VaultSecret"]:
        """Every account's live OAuth connections at an audience."""
        query = select(cls).where(
            cls.kind == SecretKind.OAUTH, cls.audience == audience, cls.revoked_at.is_(None)
        )
        return list(await session.scalars(query.order_by(cls.created_at, cls.id)))

    @classmethod
    async def list_account_connections(
        cls, session: AsyncSession, audience: str, account_id: str | None
    ) -> list["VaultSecret"]:
        """One account's live OAuth connections at an audience. None is the appliance's own."""
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.kind == SecretKind.OAUTH,
                    cls.audience == audience,
                    cls.account_id == account_id,
                    cls.revoked_at.is_(None),
                )
                .order_by(cls.created_at, cls.id)
            )
        )

    @classmethod
    async def get_last_connection(
        cls, session: AsyncSession, audience: str, account_id: str | None
    ) -> "VaultSecret | None":
        """The account's first live connection at an audience, or else the one that ended
        last."""
        return await session.scalar(
            select(cls)
            .where(
                cls.kind == SecretKind.OAUTH,
                cls.audience == audience,
                cls.account_id == account_id,
            )
            .order_by(cls.revoked_at.desc().nulls_first(), cls.created_at, cls.id)
            .limit(1)
        )

    @classmethod
    async def list_service_people_counts(cls, session: AsyncSession) -> dict[str, int]:
        """By audience, the number of accounts with a live sign-in at each service."""
        statement = (
            select(cls.audience, func.count(cls.account_id.distinct()))
            .where(
                cls.kind == SecretKind.OAUTH,
                cls.revoked_at.is_(None),
                cls.audience.startswith(Audience.service("")),
            )
            .group_by(cls.audience)
        )
        return dict((await session.execute(statement)).all())

    @classmethod
    async def get_for_identity(
        cls, session: AsyncSession, audience: str, account_id: str | None, key: str, value
    ) -> "VaultSecret | None":
        return (
            await session.scalars(
                select(cls)
                .where(
                    cls.kind == SecretKind.OAUTH,
                    cls.audience == audience,
                    cls.account_id == account_id,
                    cls.identity[key].astext == str(value),
                )
                .order_by(cls.revoked_at.is_(None).desc(), cls.updated_at.desc())
                .limit(1)
            )
        ).first()

    @classmethod
    async def list_owned_by(
        cls, session: AsyncSession, account_id: str | None
    ) -> list["VaultSecret"]:
        # The audit read, revoked rows included.
        return list(
            await session.scalars(
                select(cls)
                .where(cls.kind == SecretKind.OAUTH, cls.account_id == account_id)
                .order_by(cls.created_at, cls.id)
            )
        )

    async def get_grant(self) -> dict:
        """The live row's grant, read past the identity map, so a refresher never
        presents a token that a peer already rotated."""
        if fresh_row := await VaultSecret.reload(self.session, self.id):
            return fresh_row.secrets
        # The services package imports the vault.
        from druks.services.exceptions import SignedOutError

        raise SignedOutError(self.audience_name, "the connection was revoked mid-refresh")

    async def update_refresh_token(self, rotated: str) -> None:
        # The provider already invalidated the old token. A later rollback of the
        # enclosing transaction must not lose the new one, so this commits on its own.
        async with get_session(self.session.bind) as own_session:
            fresh_row = await own_session.get(VaultSecret, self.id)
            stored_count = (
                await own_session.execute(
                    update(VaultSecret)
                    .where(VaultSecret.id == self.id, VaultSecret.revoked_at.is_(None))
                    .values(secrets={**dict(fresh_row.secrets), "refresh_token": rotated})
                )
            ).rowcount
            await own_session.commit()
        if stored_count:
            # Expire, never assign: the enclosing commit must not rewrite secrets
            # over a revoke that lands between the two commits.
            self.session.expire(self, ["secrets"])
            return
        from druks.services.exceptions import SignedOutError

        raise SignedOutError(self.audience_name, "the connection was revoked mid-refresh")

    @property
    def audience_name(self) -> str:
        """The name behind the namespace: the provider id, the slug, the server."""
        return self.audience.partition(":")[2]

    @property
    def is_managed(self) -> bool:
        """Whether druks.toml installed this provider key. Only a start changes it then."""
        return self.identity.get("managed", False)

    @property
    def is_live(self) -> bool:
        return not self.revoked_at

    @property
    def is_connected(self) -> bool:
        """False once the token expires or the row is revoked."""
        return self.is_live and (not self.expires_at or self.expires_at > Base.utc_now())

    @property
    def key_tail(self) -> str:
        return self.secrets["value"][-4:]

    def get_fingerprint(self) -> str:
        """A digest of the row's secrets under the installation's key. It changes when
        they change, and it says nothing about them without the key. The issuer
        records it for each answer, so a sandbox with another one holds an old value."""
        key = get_settings().secrets_key.get_secret_value().encode()
        secrets = json.dumps(dict(self.secrets), sort_keys=True)
        return hmac.new(key, f"{self.id}:{secrets}".encode(), hashlib.sha256).hexdigest()

    def get_auth(self, name: str) -> tuple[str, str]:
        """The request header that a box's secrets proxy puts the value under ``name`` in, and
        the word before the value there, both empty for ``Authorization: Bearer``. A header row
        names its own header. The rows that a service holds itself, its card and the grant of
        its installed app, take the header and the word that the service gives. A person's
        sign-in is a bearer token."""
        if self.audience == Audience.service(self.audience_name) and not self.account_id:
            return service_registry.get(self.audience_name).Authentication.get_auth(name, self)
        return self.header, ""

    async def update_secrets(self, secrets: dict, *, expires_at: datetime | None) -> None:
        """A rotation's write, on the live row only, so an earlier revoke keeps
        its cleared secrets. The rotation refreshes the sandboxes itself, before its
        gate lets a new call start, and the queued refresh repairs the ones it missed."""
        if self.is_live:
            await self.refresh_sandbox_secrets()
        await self.session.execute(
            update(type(self))
            .where(type(self).id == self.id, type(self).revoked_at.is_(None))
            .values(secrets=secrets, expires_at=expires_at, last_refreshed_at=Base.utc_now())
        )
        await self.session.refresh(self)

    async def revoke(self, reason: str = "") -> bool:
        """Whether this call ended the row. A repeat revoke keeps the first stamp. The
        sandboxes that hold the row lose it.

        An OAuth grant also loses the access tokens minted from it, and publishes
        ``oauth.disconnected``. When the provider can revoke the grant, the row keeps
        what that call needs under ``revocation``, and a queued task makes the call
        after the revoke commits. The provider already ended a grant that it answered
        with ``invalid_grant``, so that reason queues no call."""
        # The durable package imports the vault.
        from druks.durable.constants import TASK_QUEUE
        from druks.durable.engine import enqueue_in_transaction

        now = Base.utc_now()
        kept_secrets = {}
        if self.is_live:
            await self.refresh_sandbox_secrets()
            if reason != "invalid_grant" and (revocation := await self.get_revocation()):
                kept_secrets = {"revocation": revocation}
                # The task is queued before the row changes, so the two commit together.
                await enqueue_in_transaction(
                    self.session,
                    {
                        "workflow_name": REVOKE_GRANT_WORKFLOW,
                        "queue_name": TASK_QUEUE,
                        "workflow_id": str(uuid7()),
                    },
                    self.id,
                )
        revoked_count = (
            await self.session.execute(
                update(VaultSecret)
                .where(VaultSecret.id == self.id, VaultSecret.revoked_at.is_(None))
                .values(revoked_at=now, revoked_reason=reason, secrets=kept_secrets)
            )
        ).rowcount
        self.revoked_at = self.revoked_at or now
        self.revoked_reason = self.revoked_reason or reason
        if revoked_count:
            self.secrets = kept_secrets
            if self.kind == SecretKind.OAUTH:
                await VaultSecret.revoke_tokens(self.session, Audience.oauth(self.id))
                await publish(
                    self.session,
                    "oauth.disconnected",
                    # A service goes by its slug. An MCP server keeps its namespace.
                    provider=self.audience.removeprefix(Audience.service("")),
                    connection_id=self.id,
                    account_id=self.account_id,
                )
        return bool(revoked_count)

    async def revoke_others(self, reason: str) -> None:
        """Revoke the other live connections of this row's account at its audience."""
        others = await self.session.scalars(
            select(VaultSecret).where(
                VaultSecret.kind == SecretKind.OAUTH,
                VaultSecret.audience == self.audience,
                VaultSecret.account_id == self.account_id,
                VaultSecret.revoked_at.is_(None),
                VaultSecret.id != self.id,
            )
        )
        for other in others.all():
            await other.revoke(reason)

    async def get_revocation(self) -> dict:
        """What the provider needs to revoke this grant (RFC 7009): the refresh token,
        and the client with its revocation endpoint. Empty when the grant ends only in
        Druks."""
        # A grant that the vault migration made can hold no refresh token.
        if self.kind != SecretKind.OAUTH or not self.secrets.get("refresh_token"):
            return {}
        client = {}
        if self.audience.startswith("mcp:"):
            # The grant holds the client of its consent.
            client = {
                "revocation_endpoint": self.secrets.get("revocation_endpoint", ""),
                "client_id": self.secrets.get("client_id", ""),
                "client_secret": await self.get_client_secret(),
                "basic_auth": self.secrets.get("basic_auth", False),
            }
        elif (
            service := service_registry.get(self.audience_name)
        ) and service.Authentication.get_client().revocation_endpoint:
            # The card can change before the task runs, so the grant keeps the client.
            oauth_client = await service.get_oauth_client()
            client = {
                "revocation_endpoint": oauth_client.revocation_endpoint,
                "client_id": oauth_client.client_id,
                "client_secret": oauth_client.client_secret,
                "basic_auth": oauth_client.basic_auth,
            }
        if client.get("revocation_endpoint"):
            return {"refresh_token": self.secrets["refresh_token"], "client": client}
        return {}

    async def get_client_secret(self) -> str:
        """The secret of the client that an MCP grant refreshes through. A grant of the
        client that an admin set keeps no copy, so that one save of a new secret serves
        every grant. Empty for a public client, and when that client is gone."""
        if "client_secret" in self.secrets:
            return self.secrets["client_secret"]
        client = await VaultSecret.lookup(self.session, SecretKind.APP_KEY, self.audience)
        return client.secrets["client_secret"] if client else ""

    async def refresh_sandbox_secrets(self) -> None:
        """Queue a refresh of this row's secret in the sandboxes that hold an older
        value. A sandbox keeps a fetched value until the value expires, and only a
        refresh ends it early. A write queues the refresh before it changes the row,
        so the two commit together, also in a session that commits each operation
        on its own. A rollback drops both."""
        # The durable package imports the vault.
        from druks.durable.constants import TASK_QUEUE
        from druks.durable.engine import enqueue_in_transaction

        # A minted token is a cache of its grant. A sandbox holds the grant, and the
        # issuer mints from it, so no sandbox holds a minted row.
        if not self.audience.startswith((Audience.oauth(), Audience.resource())):
            await enqueue_in_transaction(
                self.session,
                {
                    "workflow_name": REFRESH_SANDBOX_SECRETS_WORKFLOW,
                    "queue_name": TASK_QUEUE,
                    # No deduplication: a refresh in progress can pass a sandbox before
                    # this change commits, so each change queues its own.
                    "workflow_id": str(uuid7()),
                },
                self.id,
            )

    async def issue_token(
        self, resources: tuple[str, ...], *, name: str = "", access: str = "", host_id: str = ""
    ) -> tuple[str, datetime | None]:
        """The token a box fetches under ``name``, and its expiry. A rotation skips
        the refresh request for ``host_id``, the box that asks."""
        if not self.is_live:
            raise SecretRevokedError(self.audience)
        if self.audience == Audience.service(self.audience_name) and self.kind != SecretKind.OAUTH:
            # An OAuth row at this audience is the service's grant, not its own row.
            service = service_registry.get(self.audience_name)
            return await service.issue_token(resources, name=name, access=access)
        if self.kind == SecretKind.STATIC:
            # A header row holds one secret.
            [secret] = self.secrets.values()
            return secret, None
        if self.kind == SecretKind.OAUTH:
            if self.audience.startswith("mcp:"):
                from druks.mcp import oauth

                return await oauth.get_access_token(
                    self.session, self.audience_name, self.account_id
                )
            service = service_registry.get(self.audience_name)
            if access:
                return await service.Authentication.issue_token(
                    resources, access=access, sign_in=self
                )
            client = await service.get_oauth_client()
            # The entry of a sign-in names the scopes of its token, or none for the grant.
            return await client.get_access_token(self.session, connection=self, scopes=resources)
        from druks.harnesses.providers import get_provider

        token = await get_provider(self.audience_name).issue_token(
            self.session, self.id, except_host_id=host_id
        )
        return token.access_token, token.expires_at
