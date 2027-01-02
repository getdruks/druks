from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import Boolean, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.core.models import Uuid7Pk
from druks.mcp.catalog import mcp_server_registry
from druks.mcp.constants import (
    BEARER_HEADER,
    BROWSER_SERVER_NAME,
    DRUKS_SERVER_NAME,
    NAME_PATTERN,
    RIG_SERVER_NAME,
)
from druks.mcp.datastructures import McpServerAccess
from druks.mcp.enums import Credential, IdentityMode
from druks.mcp.exceptions import (
    InvalidServerNameError,
    McpServerNotFoundError,
    ReservedServerNameError,
)
from druks.mcp.helpers import get_grant_account, get_host_service
from druks.models import Base
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret


class McpServer(Base, Uuid7Pk):
    __tablename__ = "mcp_servers"

    # A row is the operator's overlay: a custom server they added, or a built-in
    # they set state on. Either carries its own url.
    name: Mapped[str] = mapped_column(String, unique=True)
    url: Mapped[str] = mapped_column(String)
    # Whether delivery mints the Authorization bearer from a stored grant.
    # Otherwise the server authenticates through its header rows (a pasted
    # bearer is the Authorization header spelled out).
    is_oauth: Mapped[bool] = mapped_column(Boolean, default=False)
    # The plain declared header values from the server's spec. A secret one,
    # like the bearer itself, is a vault row at the server's audience.
    headers: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Whose credential a run uses: each account's own (per_user) or one shared.
    identity_mode: Mapped[str | None]
    # The scopes a connect requests at the provider. None requests the scopes
    # the server advertises.
    scopes: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def list_all(cls, session: AsyncSession) -> list["McpServer"]:
        return list((await session.execute(select(cls).order_by(cls.name))).scalars())

    @classmethod
    async def get_for_name(cls, session: AsyncSession, name: str) -> "McpServer | None":
        return (await session.execute(select(cls).where(cls.name == name))).scalar_one_or_none()

    @classmethod
    async def list_merged(cls, session: AsyncSession) -> dict[str, dict]:
        """The installation's servers by name: each built-in server with the operator's row
        of the same name over it, then the operator's other servers."""
        # A secret is the vault row itself. Druks reads its value where it enters a run.
        rows = {server.name: server for server in await cls.list_all(session)}
        secret_headers: dict[str, dict[str, VaultSecret]] = {}
        for secret in await VaultSecret.list_installation_tokens(session):
            secret_headers.setdefault(secret.audience_name, {})[secret.header] = secret
        servers: dict[str, dict] = {}
        for definition in mcp_server_registry.all():
            name = definition["name"]
            row = rows.pop(name, None)
            servers[name] = {
                "name": name,
                "url": definition["url"],
                "is_oauth": definition["is_oauth"],
                "is_enabled": row.is_enabled if row else definition["enabled"],
                "headers": row.headers if row else {},
                "secret_headers": secret_headers.get(name, {}),
                "identity_mode": row.identity_mode if row else None,
                "scopes": row.scopes if row else None,
                "builtin": True,
            }
        for row in rows.values():
            servers[row.name] = {
                "name": row.name,
                "url": row.url,
                "is_oauth": row.is_oauth,
                "is_enabled": row.is_enabled,
                "headers": row.headers,
                "secret_headers": secret_headers.get(row.name, {}),
                "identity_mode": row.identity_mode,
                "scopes": row.scopes,
                "builtin": False,
            }
        return servers

    @classmethod
    async def list_access(
        cls, session: AsyncSession, account_id: str | None
    ) -> list[McpServerAccess]:
        default_account = await Account.get_default(session)
        is_default = bool(default_account) and default_account.id == account_id
        catalog = await Catalog.current(session)
        accesses = []
        for server in (await cls.list_merged(session)).values():
            service = get_host_service(server["url"], catalog)
            uses_service_sign_in = bool(
                server["is_oauth"] and service and await service.has_sign_in(session)
            )
            connection = None
            secret_headers = server["secret_headers"]
            if not server["is_oauth"]:
                credential = Credential.HEADERS
                if server["identity_mode"] == IdentityMode.PER_USER:
                    rows = await VaultSecret.list_secret_headers(
                        session, Audience.mcp(server["name"]), account_id
                    )
                    secret_headers = {row.header: row for row in rows}
            elif uses_service_sign_in:
                credential = Credential.SERVICE_CONNECTION
                connection = await VaultSecret.get_last_connection(
                    session, Audience.service(service.slug), account_id
                )
            else:
                credential = Credential.GRANT
                if server["identity_mode"]:
                    grant_account = get_grant_account(server["identity_mode"], account_id)
                    connection = await VaultSecret.get_last_connection(
                        session, Audience.mcp(server["name"]), grant_account
                    )
            secret = None
            if connection and connection.is_live:
                secret = connection
            elif server["is_oauth"] and is_default and service and await service.has_login(session):
                # Only the default account, which runs with no person to act as, falls back
                # to the service's login. Everyone else connects their own grant.
                credential = Credential.SERVICE_LOGIN
                connection = None
                secret = await VaultSecret.lookup(
                    session, service.secret_kind, Audience.service(service.slug)
                )
            service_slug = service.slug if service else None
            client = await VaultSecret.lookup(
                session, SecretKind.APP_KEY, Audience.mcp(server["name"])
            )
            accesses.append(
                McpServerAccess(
                    **server | {"secret_headers": secret_headers},
                    service=service_slug,
                    uses_service_sign_in=uses_service_sign_in,
                    credential=credential,
                    secret=secret,
                    connection=connection,
                    client_id=client.identity["client_id"] if client else None,
                )
            )
        return accesses

    @classmethod
    async def get_access(
        cls, session: AsyncSession, name: str, account_id: str | None
    ) -> McpServerAccess | None:
        accesses = await cls.list_access(session, account_id)
        return next((access for access in accesses if access.name == name), None)

    @classmethod
    async def store_login(
        cls, session: AsyncSession, name: str, login: VaultSecret, account_id: str | None
    ) -> VaultSecret:
        """Write a service's login to the account's header row for the server. The issuer
        answers a header row verbatim. The service's row holds only its fields."""
        service = service_registry.get(login.audience_name)
        return await VaultSecret.store(
            session,
            SecretKind.STATIC,
            Audience.mcp(name),
            secrets={"value": service.Authentication.get_authorization(login)},
            account_id=account_id,
            header=BEARER_HEADER,
        )

    @classmethod
    async def remove_login(cls, session: AsyncSession, mcp_host: str) -> None:
        """Remove the header rows ``store_login`` wrote at the servers of ``mcp_host``."""
        default_account = await Account.get_default(session)
        for server in (await cls.list_merged(session)).values():
            if server["is_oauth"] and urlsplit(server["url"]).hostname == mcp_host:
                rows = await VaultSecret.list_secret_headers(
                    session, Audience.mcp(server["name"]), default_account.id
                )
                for row in rows:
                    await row.revoke("service_disconnected")

    @classmethod
    async def list_enabled(cls, session: AsyncSession) -> list[dict]:
        return [
            server for server in (await cls.list_merged(session)).values() if server["is_enabled"]
        ]

    @classmethod
    async def get_or_create(cls, session: AsyncSession, name: str) -> "McpServer":
        """The server's row. A built-in has none until an operator sets state on it. Its
        first row carries the url and the enable state that the built-in ships with."""
        server = await cls.get_for_name(session, name)
        if server:
            return server
        if name in mcp_server_registry:
            definition = mcp_server_registry.get(name)
            return await cls.create(
                session, name=name, url=definition["url"], is_enabled=definition["enabled"]
            )
        raise McpServerNotFoundError(name)

    @classmethod
    async def set_enabled(cls, session: AsyncSession, name: str, is_enabled: bool) -> None:
        server = await cls.get_or_create(session, name)
        server.is_enabled = is_enabled

    @classmethod
    async def set_scopes(cls, session: AsyncSession, name: str, scopes: list[str] | None) -> None:
        server = await cls.get_or_create(session, name)
        server.scopes = scopes

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        name: str,
        url: str,
        is_oauth: bool = False,
        headers: dict[str, str] | None = None,
        secret_headers: dict[str, str] | None = None,
        is_enabled: bool = True,
        account_id: str | None = None,
    ) -> "McpServer":
        """``account_id`` names the account that holds the secret headers. The server
        then holds a key per person. None keeps one set for the installation."""
        if name in (DRUKS_SERVER_NAME, BROWSER_SERVER_NAME, RIG_SERVER_NAME):
            raise ReservedServerNameError(name)
        if not NAME_PATTERN.match(name):
            raise InvalidServerNameError(name)
        identity_mode = IdentityMode.PER_USER if account_id else None
        server = cls(
            name=name,
            url=url,
            is_oauth=is_oauth,
            headers=headers or {},
            is_enabled=is_enabled,
            identity_mode=identity_mode,
        )
        session.add(server)
        await session.flush()
        await server.set_secret_headers(account_id, secret_headers or {})
        return server

    async def set_secret_headers(
        self, account_id: str | None, secret_headers: dict[str, str]
    ) -> None:
        """Replace the secret headers that the account's key replaces. See
        ``get_key_holder``."""
        await self.remove_secret_headers(account_id)
        holder = self.get_key_holder(account_id)
        for header, value in secret_headers.items():
            await VaultSecret.store(
                self.session,
                SecretKind.STATIC,
                Audience.mcp(self.name),
                secrets={"value": value},
                account_id=holder,
                header=header,
            )

    async def remove_secret_headers(self, account_id: str | None) -> None:
        audience = Audience.mcp(self.name)
        holder = self.get_key_holder(account_id)
        for secret in await VaultSecret.list_secret_headers(self.session, audience, holder):
            await secret.revoke("user")

    def get_key_holder(self, account_id: str | None) -> str | None:
        """Whose secret headers a key from ``account_id`` replaces. On a server that takes
        a key per person, it is that account's own. Elsewhere it is the shared set of the
        installation (None)."""
        return account_id if self.identity_mode == IdentityMode.PER_USER else None

    async def delete(self) -> None:
        audience = Audience.mcp(self.name)
        for secret in await VaultSecret.list_tokens(self.session, audience):
            await secret.revoke("server_removed")
        if client := await VaultSecret.lookup(self.session, SecretKind.APP_KEY, audience):
            await client.revoke("server_removed")
        await self.session.delete(self)
        await self.session.flush()
