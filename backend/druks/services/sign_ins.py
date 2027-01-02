"""The sign-ins of a person that a sandbox of their agent holds. Druks reads them for a
chat turn and for a task of a saved agent. App code does not."""

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.mcp import models as mcp_models
from druks.mcp.enums import Credential
from druks.mcp.helpers import get_host_service
from druks.registry import service_registry
from druks.sandbox.models import SecretRef
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret

from .base import Connection
from .github.services import Github


async def list_sign_in_names(session: AsyncSession) -> set[str]:
    """The names that ``list_sign_ins`` gives every account: each enabled MCP server and
    each service whose sign-in rides into the sandbox. It reads no sign-in, so it needs
    no account."""
    names = {
        service.slug
        for service in service_registry.all()
        if service.host and await service.has_sign_in(session)
    }
    for server in await mcp_models.McpServer.list_enabled(session):
        service = get_host_service(server["url"])
        names.add(service.slug if service else server["name"])
    return names


async def list_sign_ins(
    session: AsyncSession, account: Account, services: Sequence[str] | None = None
) -> list[dict]:
    """What an operator's agent reaches, as prompt facts: each enabled MCP server and
    each service whose sign-in rides into the sandbox. A saved agent lists its
    ``services`` by the name of a fact here, and reaches only those."""
    sign_ins = {}
    for access in await mcp_models.McpServer.list_access(session, account.id):
        if access.is_enabled:
            if access.service:
                title = service_registry.get(access.service).title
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
    for service in service_registry.all():
        if service.host and await service.has_sign_in(session):
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account.id
            )
            sign_in = {
                "name": service.slug,
                "title": service.title,
                "host": service.host,
                "header": "",
                "credential": Credential.SERVICE_CONNECTION,
                "connected": bool(rows),
                "profile": {},
            }
            if rows:
                # With no sign-in, the card that fills the host may not exist.
                sign_in["host"] = await service.get_host()
                sign_in["profile"] = service.get_profile(rows[0].identity)
                # At GitHub's host Drukbox signs in git and gh, and ignores the variable and the
                # header that Druks names.
                if sign_in["host"] != Github.host:
                    ref = SecretRef(name=service.slug, secret_id=rows[0].id, host=sign_in["host"])
                    header, prefix = ref.get_auth(rows[0])
                    sign_in["header"] = f"{header}: {prefix}${ref.variable}"
            sign_ins[service.slug] = sign_in
    return [
        sign_in
        for sign_in in sign_ins.values()
        # ast-grep-ignore: rule-2 -- An empty list reaches nothing; None reaches all, as the Bot.
        if services is None or sign_in["name"] in services
    ]


async def list_connections(
    session: AsyncSession, account: Account, services: Sequence[str] | None = None
) -> list[Connection]:
    """The account's sign-in at each service whose sign-in rides into a sandbox. For a
    saved agent, only at the ``services`` that it lists."""
    connections = []
    for service in service_registry.all():
        # ast-grep-ignore: rule-2 -- An empty list reaches nothing; None reaches all, as the Bot.
        is_listed = services is None or service.slug in services
        if service.host and is_listed and await service.has_sign_in(session):
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account.id
            )
            # A sandbox has one variable per service, so it holds one sign-in.
            connections.extend(Connection(service, row) for row in rows[:1])
    return connections
