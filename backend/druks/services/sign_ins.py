"""What an agent's prompt says about the services that its sandbox reaches: the sign-ins
of a person that a sandbox of their agent holds, the facts that Druks keeps about each
service, and the logins of each person at the services that map people. App code reads
none of them."""

from collections.abc import Collection, Iterable, Sequence
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.mcp import models as mcp_models
from druks.mcp.enums import Credential
from druks.prompts.resolver import render_prompt
from druks.registry import service_registry
from druks.sandbox.datastructures import McpServer
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret

from .base import Connection
from .constants import SERVICE_FACT_LINE_CHARS, SERVICE_FACTS_CHARS
from .models import ServiceFacts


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
    session: AsyncSession,
    account_id: str | None,
    connections: Sequence[Connection],
    mcp_servers: Sequence[McpServer],
    *,
    workspace_server_names: Collection[str] = (),
) -> list[dict]:
    """What Druks knows about each service that a box reaches, through one of its
    ``connections`` or one of the ``mcp_servers`` that it reaches as ``account_id``. A
    server of ``workspace_server_names`` signs in with a row of the workspace, which is one
    of ``connections``, and never with the registry's server of the same name. An
    entry holds the ``agent_facts`` of the service's card, ``at`` the time that Druks last
    stored the card, or, with ``is_read``, the ``ServiceFacts`` that the service reads with
    the box's credential, as ``Service.get_reached_facts`` narrows them to the
    connection's ``resources``, ``at`` the time that it read them. When the box reaches two
    or more services that are ``is_in_people_map``, the last entry names each account that
    has signed in to two or more of them, with its login at each, ``at`` the time that
    Druks last stored any of these sign-ins. Each entry gives its facts as the ``lines``
    that fit in its share of the block. An entry that does not fit ends with a line that
    says how many facts it leaves out: "N more not shown"."""
    reached = {connection.service: connection for connection in connections}
    mcp_hosts = {urlsplit(server.url).hostname for server in mcp_servers}
    if mcp_hosts:
        # The box signs in to the MCP server of a service with the row of the access: the
        # person's sign-in, or the card for the default account. The account is the one that
        # ``Workspace.get_all_mcp_servers`` reads the accesses of.
        owner = await Account.get_secrets_owner(session, account_id)
        for access in await mcp_models.McpServer.list_access(session, owner.id if owner else None):
            if (
                access.service
                and access.name not in workspace_server_names
                and access.secret
                and access.secret.audience == Audience.service(access.service)
                and urlsplit(access.url).hostname in mcp_hosts
            ):
                service = service_registry.get(access.service)
                reached.setdefault(service, Connection(service, access.secret))
    service_facts = []
    mapped = []
    for service in service_registry.all():
        is_reached = service in reached or service.mcp_host in mcp_hosts
        if service.is_in_people_map and is_reached:
            mapped.append(service)
        if service.agent_facts and is_reached:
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
                    {
                        "title": service.title,
                        "facts": facts,
                        "at": card.updated_at,
                        "is_read": False,
                    }
                )
        if service in reached:
            connection = reached[service]
            row = await ServiceFacts.get_for_connection(session, connection)
            if row:
                service_facts.append(
                    {
                        "title": service.title,
                        "facts": service.get_reached_facts(row.facts, connection.resources),
                        "at": row.fetched_at,
                        "is_read": True,
                    }
                )
    # Only a person's own sign-ins link their accounts. A match by name or email can be
    # wrong, and then a review or an assignment goes to another person.
    if len(mapped) > 1:
        sign_ins = {}
        for service in mapped:
            for row in await VaultSecret.list_connections(session, Audience.service(service.slug)):
                # The service's own grant is no person's.
                if row.account:
                    sign_ins.setdefault(row.account, {}).setdefault(service, row)
        people = {account: rows for account, rows in sign_ins.items() if len(rows) > 1}
        if people:
            facts = {}
            for account in sorted(people, key=lambda account: account.username):
                facts[account.username] = []
                for service, row in people[account].items():
                    login = Connection(service, row).login
                    name = service.get_profile(row.identity).get("name")
                    facts[account.username].append(
                        f"{service.title} {name} ({login})"
                        if name and login
                        else f"{service.title} {name or login}"
                    )
            service_facts.append(
                {
                    "title": "Each Druks account and its own logins at these services",
                    "facts": facts,
                    "at": max(row.updated_at for rows in people.values() for row in rows.values()),
                    "is_read": False,
                }
            )
    if service_facts:
        return await _fit_in_block(service_facts)
    return service_facts


async def _fit_in_block(service_facts: list[dict]) -> list[dict]:
    """Each entry of ``service_facts`` with, in place of its facts, the ``lines`` of as many
    of them as fit in its share of ``SERVICE_FACTS_CHARS``. Druks splits the room that the
    template leaves evenly among the entries. An entry that needs less than its share
    gives the rest to the others. An entry keeps its first facts, and its last line counts
    those that it cuts."""
    entries = [
        {name: value for name, value in entry.items() if name != "facts"} for entry in service_facts
    ]
    # The template's header and the title of each entry, without a line.
    frame = await render_prompt(
        "chat/_service_facts.md", service_facts=[{**entry, "lines": []} for entry in entries]
    )
    room = SERVICE_FACTS_CHARS - len(frame)
    lines = [
        [_get_line(label, value) for label, value in entry["facts"].items()]
        for entry in service_facts
    ]
    smallest_first = sorted(range(len(entries)), key=lambda index: _get_size(lines[index]))
    for position, index in enumerate(smallest_first):
        share = room // (len(smallest_first) - position)
        told = lines[index]
        if _get_size(told) > share:
            # The line that counts the cut facts takes room in the share too.
            used = _get_size([f"{len(told)} more not shown"])
            kept = []
            for line in told:
                used += _get_size([line])
                if used > share:
                    break
                kept.append(line)
            told = [*kept, f"{len(told) - len(kept)} more not shown"]
        room -= _get_size(told)
        entries[index]["lines"] = told
    return entries


def _get_line(label: str, value: str | list[str]) -> str:
    """The text of a fact, cut at ``SERVICE_FACT_LINE_CHARS``."""
    # ast-grep-ignore: rule-3 -- A fact is a text or a list of texts, as get_facts gives it.
    text = f"{label}: {', '.join(value) if isinstance(value, list) else value}"
    if len(text) > SERVICE_FACT_LINE_CHARS:
        return text[: SERVICE_FACT_LINE_CHARS - 1] + "…"
    return text


def _get_size(lines: Iterable[str]) -> int:
    # The template writes each line after "  - " and ends it with a line break.
    return sum(len("  - ") + len(line) + 1 for line in lines)
