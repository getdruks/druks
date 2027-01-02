"""The sign-ins of a person that a sandbox of their agent holds. Druks reads them for a
chat turn and for a task of a saved agent. App code does not."""

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.mcp import models as mcp_models
from druks.mcp.enums import Credential
from druks.mcp.helpers import get_host_service
from druks.sandbox.models import SecretRef
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret

from .base import Connection
from .github.services import Github


async def list_sign_in_names(session: AsyncSession) -> set[str]:
    """The names that ``list_sign_ins`` gives every account: each enabled MCP server and
    each service whose sign-in rides into the sandbox. It reads no sign-in, so it needs
    no account."""
    catalog = await Catalog.current(session)
    names = {
        service.slug
        for service in catalog.list_services()
        if service.host and await service.has_sign_in(session)
    }
    for server in await mcp_models.McpServer.list_enabled(session):
        service = get_host_service(server["url"], catalog)
        names.add(service.slug if service else server["name"])
    return names


async def list_sign_ins(
    session: AsyncSession, account: Account, services: Sequence[str] | None = None
) -> list[dict]:
    """What an operator's agent reaches: each enabled MCP server and each service whose
    sign-in rides into the sandbox. A saved agent lists its ``services`` by the name of a
    fact here, and reaches only those. ``host`` is as the service declares it, so that
    ``web`` can answer with no class of a service."""
    catalog = await Catalog.current(session)
    sign_ins = {}
    for access in await mcp_models.McpServer.list_access(session, account.id):
        if access.is_enabled:
            if access.service:
                title = catalog.services[access.service].title
            else:
                title = access.name
            sign_ins[access.service or access.name] = {
                "name": access.service or access.name,
                "title": title,
                "host": "",
                "header": "",
                "credential": access.credential,
                "connected": access.has_token,
                "profile": {},
            }
    for service in catalog.list_services():
        if service.host and await service.has_sign_in(session):
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account.id
            )
            sign_ins[service.slug] = {
                "name": service.slug,
                "title": service.title,
                "host": service.host,
                "header": "",
                "credential": Credential.SERVICE_CONNECTION,
                "connected": bool(rows),
                "profile": service.auth.get_profile(rows[0].identity) if rows else {},
            }
    return [
        sign_in
        for sign_in in sign_ins.values()
        # ast-grep-ignore: rule-2 -- An empty list reaches nothing; None reaches all, as the Bot.
        if services is None or sign_in["name"] in services
    ]


async def list_sign_in_facts(
    session: AsyncSession, account: Account, services: Sequence[str] | None = None
) -> list[dict]:
    """``list_sign_ins`` for a prompt: each connected sign-in has the host that its card
    fills in and the header that uses it. Only the worker has the class that knows them."""
    facts = {}
    for connection in await list_connections(session, account, services):
        slug = connection.service.slug
        host = await connection.service.get_host()
        facts[slug] = {"host": host}
        # At GitHub's host Drukbox signs in git and gh, and ignores the variable and the
        # header that Druks names.
        if host != Github.host:
            ref = SecretRef(name=slug, secret_id=connection.row.id, host=host)
            header, prefix = ref.get_auth(connection.row)
            facts[slug]["header"] = f"{header}: {prefix}${ref.variable}"
    return [
        sign_in | facts.get(sign_in["name"], {})
        for sign_in in await list_sign_ins(session, account, services)
    ]


async def list_connections(
    session: AsyncSession, account: Account, services: Sequence[str] | None = None
) -> list[Connection]:
    """The account's sign-in at each service whose sign-in rides into a sandbox. For a
    saved agent, only at the ``services`` that it lists."""
    connections = []
    for service in (await Catalog.current(session)).list_services():
        # ast-grep-ignore: rule-2 -- An empty list reaches nothing; None reaches all, as the Bot.
        is_listed = services is None or service.slug in services
        if service.host and is_listed and await service.has_sign_in(session):
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account.id
            )
            # A sandbox has one variable per service, so it holds one sign-in.
            connections.extend(Connection.of_row(row) for row in rows[:1])
    return connections
