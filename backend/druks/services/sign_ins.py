"""What an agent's prompt says about the services that its sandbox reaches: the sign-ins
of a person that a sandbox of their agent holds, and the facts that Druks keeps about each
service. App code reads none of them."""

from collections.abc import Sequence
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from druks.mcp import models as mcp_models
from druks.mcp.enums import Credential
from druks.registry import service_registry
from druks.sandbox.datastructures import McpServer
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret

from .base import Connection


async def list_sign_ins(
    session: AsyncSession, account_id: str, services: Sequence[str] | None = None
) -> list[dict]:
    """What an operator's agent reaches, as prompt facts: each enabled MCP server and
    each service whose sign-in rides into the sandbox. A saved agent lists its
    ``services`` by the name of a fact here, and reaches only those."""
    sign_ins = {}
    for access in await mcp_models.McpServer.list_access(session, account_id):
        if access.is_enabled:
            if access.service:
                title = service_registry.get(access.service).title
            else:
                title = access.name
            sign_ins[access.service or access.name] = {
                "name": access.service or access.name,
                "title": title,
                "host": "",
                "credential": access.credential,
                "connected": access.has_token,
                "profile": {},
            }
    for service in service_registry.all():
        if service.host and service.Authentication.has_sign_in():
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account_id
            )
            sign_ins[service.slug] = {
                "name": service.slug,
                "title": service.title,
                # With no sign-in, the card that fills the host may not exist.
                "host": await service.get_host() if rows else service.host,
                "credential": Credential.SERVICE_CONNECTION,
                "connected": bool(rows),
                "profile": service.get_profile(rows[0].identity) if rows else {},
            }
    return [
        sign_in
        for sign_in in sign_ins.values()
        # ast-grep-ignore: rule-2 -- An empty list reaches nothing; None reaches all, as the Bot.
        if services is None or sign_in["name"] in services
    ]


async def list_connections(
    session: AsyncSession, account_id: str, services: Sequence[str] | None = None
) -> list[Connection]:
    """The account's sign-in at each service whose sign-in rides into a sandbox. For a
    saved agent, only at the ``services`` that it lists."""
    connections = []
    for service in service_registry.all():
        # ast-grep-ignore: rule-2 -- An empty list reaches nothing; None reaches all, as the Bot.
        is_listed = services is None or service.slug in services
        if service.host and service.Authentication.has_sign_in() and is_listed:
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(service.slug), account_id
            )
            # A sandbox has one variable per service, so it holds one sign-in.
            connections.extend(Connection(service, row) for row in rows[:1])
    return connections


async def list_service_facts(
    session: AsyncSession, connections: Sequence[Connection], mcp_servers: Sequence[McpServer]
) -> list[dict]:
    """The ``agent_facts`` of the card of each service that a box reaches, through one of
    its ``connections`` or one of its ``mcp_servers``, each under its label, with the time
    that Druks last stored the card."""
    reached = {connection.service for connection in connections}
    mcp_hosts = {urlsplit(server.url).hostname for server in mcp_servers}
    service_facts = []
    for service in service_registry.all():
        if service.agent_facts and (service in reached or service.mcp_host in mcp_hosts):
            card = await VaultSecret.lookup(
                session, service.secret_kind, Audience.service(service.slug)
            )
            identity = card.identity if card else {}
            facts = {
                label: identity[name]
                for name, label in service.agent_facts.items()
                if name in identity
            }
            if facts:
                service_facts.append(
                    {"title": service.title, "facts": facts, "stored_at": card.updated_at}
                )
    return service_facts
