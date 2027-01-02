import json
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_admin_account, current_session_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.catalog import Catalog
from druks.core.templates import render_page
from druks.mcp import oauth
from druks.mcp.catalog import mcp_server_registry
from druks.mcp.constants import HEADER_NAME_PATTERN, SCOPE_PATTERN
from druks.mcp.datastructures import McpServerAccess
from druks.mcp.enums import Credential, IdentityMode
from druks.mcp.exceptions import (
    InvalidServerNameError,
    McpServerNotFoundError,
    OauthConnectError,
    ReservedServerNameError,
)
from druks.mcp.helpers import get_grant_account, get_host_service
from druks.mcp.models import McpServer
from druks.mcp.schemas import (
    ConnectMcpServerResponse,
    CreateMcpServerRequest,
    McpServerConnectionResponse,
    McpServerDirectoryResponse,
    McpServerResponse,
    McpServerScopesResponse,
    NonBlank,
)
from druks.secrets.models import VaultSecret
from druks.services.oauth import consume_connect
from druks.settings import get_settings

router = APIRouter(prefix="/api/mcp-servers", tags=["mcp-servers"])


async def _response(session: AsyncSession, name: str) -> McpServerResponse:
    access = await McpServer.get_access(session, name, current_account_id.get())
    return McpServerResponse.model_validate(access)


def _valid_secret_headers(name: str, raw: dict[str, str]) -> dict[str, str]:
    secret_headers = {header.strip(): value for header, value in raw.items()}
    if secret_headers and all(
        HEADER_NAME_PATTERN.match(header) and value.strip()
        for header, value in secret_headers.items()
    ):
        return secret_headers
    raise HTTPException(
        status_code=422,
        detail=f"MCP server {name!r} needs a secret header with a valid name and a value.",
    )


@router.get("", response_model=list[McpServerResponse])
async def list_mcp_servers(session: SessionDep) -> list[McpServerResponse]:
    return [
        McpServerResponse.model_validate(access)
        for access in await McpServer.list_access(session, current_account_id.get())
    ]


@router.get("/directory", response_model=list[McpServerDirectoryResponse])
async def list_mcp_server_directory(session: SessionDep) -> list[dict]:
    directory = json.loads(get_settings().mcp_directory_path.read_text())
    catalog = await Catalog.current(session)
    entries = []
    for name, entry in directory.items():
        service = get_host_service(entry["url"], catalog)
        uses_service_sign_in = bool(service and await service.has_sign_in(session))
        entries.append({"name": name, **entry, "uses_service_sign_in": uses_service_sign_in})
    return entries


@router.post("", response_model=McpServerResponse, dependencies=[Depends(current_admin_account)])
async def add_mcp_server(session: SessionDep, body: CreateMcpServerRequest) -> McpServerResponse:
    if body.name in mcp_server_registry:
        raise HTTPException(
            status_code=409,
            detail=f"MCP server {body.name!r} is built-in; configure it instead of adding it.",
        )
    if await McpServer.get_for_name(session, body.name):
        raise HTTPException(
            status_code=409, detail=f"MCP server {body.name!r} already exists; remove it first."
        )
    # A blank url is an unreachable endpoint in every agent VM. Reject it here
    # rather than persist a row that fails at delivery.
    if not body.url.strip():
        raise HTTPException(status_code=422, detail=f"MCP server {body.name!r} needs a url.")
    if body.is_oauth and (body.secret_headers or body.per_user):
        raise HTTPException(
            status_code=422,
            detail=(
                f"MCP server {body.name!r} signs in with OAuth, so it takes no key. "
                "Remove secret_headers and per_user."
            ),
        )
    try:
        if body.is_oauth:
            # An OAuth server ships dark until its Connect lands.
            await McpServer.create(
                session, name=body.name, url=body.url, is_oauth=True, is_enabled=False
            )
        else:
            # A server with a key is delivered enabled, so it needs its secret
            # header now.
            secret_headers = _valid_secret_headers(body.name, body.secret_headers)
            account_id = current_account_id.get() if body.per_user else None
            await McpServer.create(
                session,
                name=body.name,
                url=body.url,
                secret_headers=secret_headers,
                account_id=account_id,
            )
    except (InvalidServerNameError, ReservedServerNameError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return await _response(session, body.name)


@router.post(
    "/directory", response_model=McpServerResponse, dependencies=[Depends(current_admin_account)]
)
async def add_directory_mcp_server(
    session: SessionDep, name: str = Body(embed=True)
) -> McpServerResponse:
    if name in mcp_server_registry:
        raise HTTPException(
            status_code=409,
            detail=f"MCP server {name!r} is built-in; configure it instead of adding it.",
        )
    if await McpServer.get_for_name(session, name):
        raise HTTPException(
            status_code=409, detail=f"MCP server {name!r} already exists; remove it first."
        )
    directory = json.loads(get_settings().mcp_directory_path.read_text())
    if name in directory:
        # Every directory server signs in with OAuth, so it ships dark until its
        # Connect lands.
        await McpServer.create(
            session, name=name, url=directory[name]["url"], is_oauth=True, is_enabled=False
        )
        return await _response(session, name)
    raise HTTPException(status_code=404, detail=f"{name!r} is not in the MCP server directory.")


@router.patch(
    "/{name}", response_model=McpServerResponse, dependencies=[Depends(current_admin_account)]
)
async def set_mcp_server_enabled(
    session: SessionDep, name: str, is_enabled: bool = Body(embed=True)
) -> McpServerResponse:
    try:
        await McpServer.set_enabled(session, name, is_enabled)
    except McpServerNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return await _response(session, name)


@router.put(
    "/{name}/headers",
    response_model=McpServerResponse,
    dependencies=[Depends(current_admin_account)],
)
async def set_mcp_server_secret_headers(
    session: SessionDep,
    name: str,
    secret_headers: Annotated[dict[str, str], Body(embed=True)],
) -> McpServerResponse:
    # The merged view decides: only a built-in's definition knows it is OAuth.
    access = await McpServer.get_access(session, name, current_account_id.get())
    if access and access.credential == Credential.HEADERS:
        server = await McpServer.get_or_create(session, name)
        await server.set_secret_headers(
            current_account_id.get(), _valid_secret_headers(name, secret_headers)
        )
        return await _response(session, name)
    raise HTTPException(status_code=404, detail=f"MCP server {name!r} takes no pasted key.")


@router.delete("/{name}/headers", status_code=204, dependencies=[Depends(current_admin_account)])
async def remove_mcp_server_secret_headers(session: SessionDep, name: str) -> None:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if access and access.credential == Credential.HEADERS:
        server = await McpServer.get_or_create(session, name)
        await server.remove_secret_headers(current_account_id.get())
        return
    raise HTTPException(status_code=404, detail=f"MCP server {name!r} takes no pasted key.")


@router.put("/{name}/headers/me", response_model=McpServerResponse)
async def set_personal_mcp_server_secret_headers(
    session: SessionDep, name: str, secret_headers: Annotated[dict[str, str], Body(embed=True)]
) -> McpServerResponse:
    """Set the caller's own key on a server that takes a key per person."""
    access = await McpServer.get_access(session, name, current_account_id.get())
    if access and access.credential == Credential.HEADERS:
        if access.identity_mode != IdentityMode.PER_USER:
            raise HTTPException(status_code=409, detail=f"MCP server {name!r} takes one key.")
        server = await McpServer.get_or_create(session, name)
        await server.set_secret_headers(
            current_account_id.get(), _valid_secret_headers(name, secret_headers)
        )
        return await _response(session, name)
    raise HTTPException(status_code=404, detail=f"MCP server {name!r} takes no pasted key.")


@router.delete("/{name}/headers/me", status_code=204)
async def remove_personal_mcp_server_secret_headers(session: SessionDep, name: str) -> None:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if access and access.credential == Credential.HEADERS:
        if access.identity_mode != IdentityMode.PER_USER:
            raise HTTPException(status_code=409, detail=f"MCP server {name!r} takes one key.")
        server = await McpServer.get_or_create(session, name)
        await server.remove_secret_headers(current_account_id.get())
        return
    raise HTTPException(status_code=404, detail=f"MCP server {name!r} takes no pasted key.")


@router.get("/{name}/connections", response_model=list[McpServerConnectionResponse])
async def list_mcp_server_connections(session: SessionDep, name: str) -> list[VaultSecret]:
    if not await McpServer.get_for_name(session, name):
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} not found")
    return await oauth.list_connections(session, name)


@router.delete("/{name}", status_code=204, dependencies=[Depends(current_admin_account)])
async def remove_mcp_server(session: SessionDep, name: str) -> None:
    if name in mcp_server_registry:
        # A built-in is druks-owned — removing it would silently drop it from
        # every agent VM; disable it instead if unwanted.
        raise HTTPException(
            status_code=409, detail=f"MCP server {name!r} is managed by druks; disable it instead."
        )
    server = await McpServer.get_for_name(session, name)
    if not server:
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} not found")
    # Revoke before the server row goes — the registration lookup needs it.
    for connection in await oauth.list_connections(session, name):
        await oauth.disconnect(session, name, connection.account_id, reason="server_removed")
    await server.delete()


@router.get("/{name}/scopes", response_model=McpServerScopesResponse)
async def get_mcp_server_scopes(session: SessionDep, name: str) -> McpServerScopesResponse:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if access and access.supports_scope_selection:
        try:
            advertised = await oauth.list_advertised_scopes(name, access.url)
        except OauthConnectError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return McpServerScopesResponse(advertised=advertised, requested=access.scopes)
    raise HTTPException(status_code=404, detail=f"MCP server {name!r} takes no scope selection.")


@router.put(
    "/{name}/scopes",
    response_model=McpServerResponse,
    dependencies=[Depends(current_admin_account)],
)
async def set_mcp_server_scopes(
    session: SessionDep, name: str, scopes: Annotated[list[str], Body(embed=True)]
) -> McpServerResponse:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if access and access.supports_scope_selection:
        if scopes and all(SCOPE_PATTERN.match(scope) for scope in scopes):
            await McpServer.set_scopes(session, name, scopes)
            return await _response(session, name)
        raise HTTPException(
            status_code=422,
            detail=f"MCP server {name!r} needs at least one scope. A scope has no spaces.",
        )
    raise HTTPException(status_code=404, detail=f"MCP server {name!r} takes no scope selection.")


@router.delete("/{name}/scopes", status_code=204, dependencies=[Depends(current_admin_account)])
async def remove_mcp_server_scopes(session: SessionDep, name: str) -> None:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if access and access.supports_scope_selection:
        await McpServer.set_scopes(session, name, None)
        return
    raise HTTPException(status_code=404, detail=f"MCP server {name!r} takes no scope selection.")


@router.put(
    "/{name}/client",
    response_model=McpServerResponse,
    dependencies=[Depends(current_admin_account)],
)
async def set_mcp_server_client(
    session: SessionDep,
    name: str,
    client_id: Annotated[NonBlank, Body()],
    client_secret: Annotated[str, StringConstraints(min_length=1), Body()],
) -> McpServerResponse:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if not access or not access.supports_scope_selection:
        raise HTTPException(
            status_code=404, detail=f"MCP server {name!r} does not run its own OAuth flow."
        )
    try:
        await oauth.set_client(
            session, name, access.url, client_id=client_id, client_secret=client_secret
        )
    except OauthConnectError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return await _response(session, name)


@router.delete("/{name}/client", status_code=204, dependencies=[Depends(current_admin_account)])
async def remove_mcp_server_client(session: SessionDep, name: str) -> None:
    client = await oauth.get_client(session, name)
    if not client:
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} has no OAuth client.")
    connections = await oauth.list_connections(session, name)
    await oauth.end_connections(session, name, connections, "client_removed")
    await client.revoke("user")


@router.post(
    "/{name}/connect",
    response_model=ConnectMcpServerResponse,
    dependencies=[Depends(current_admin_account)],
)
async def connect_mcp_server(
    session: SessionDep,
    name: str,
    identity_mode: Annotated[IdentityMode, Body(embed=True)],
) -> ConnectMcpServerResponse:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if not access or not access.is_oauth:
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} is not an OAuth server.")
    # A server that signs people in at its service uses no sign-in of its own, so an old one
    # at the server does not say whose account agents use.
    if (
        not access.uses_service_sign_in
        and access.identity_mode != identity_mode
        and await oauth.list_connections(session, name)
    ):
        raise HTTPException(
            status_code=409,
            detail=f"MCP server {name!r} already uses {access.identity_mode!r} identity.",
        )
    response = await _begin_mcp_connect(session, name, access, identity_mode)
    if access.uses_service_sign_in:
        # The account's sign-in at the service is its credential here, and a
        # sign-in belongs to one account. The service's callback knows nothing of
        # this server, so Connect is where it becomes enabled.
        await McpServer.set_enabled(session, name, is_enabled=True)
    return response


@router.post("/{name}/connect/me", response_model=ConnectMcpServerResponse)
async def connect_personal_mcp_server(session: SessionDep, name: str) -> ConnectMcpServerResponse:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if not access or not access.is_oauth:
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} is not an OAuth server.")
    if access.uses_service_sign_in or access.identity_mode == IdentityMode.PER_USER:
        return await _begin_mcp_connect(session, name, access, IdentityMode.PER_USER)
    raise HTTPException(status_code=409, detail=f"MCP server {name!r} takes no personal grant.")


async def _begin_mcp_connect(
    session: AsyncSession, name: str, access: McpServerAccess, identity_mode: IdentityMode
) -> ConnectMcpServerResponse:
    endpoint = get_settings().urls.endpoint
    if not endpoint:
        # The authorization server redirects the operator's browser back to
        # druks, so the flow needs the address that browser reaches druks at.
        raise HTTPException(
            status_code=409,
            detail="Set urls.endpoint to the base URL the operator's browser reaches druks "
            "at, to connect OAuth MCP servers.",
        )
    if access.uses_service_sign_in:
        if identity_mode == IdentityMode.PER_USER:
            return ConnectMcpServerResponse(
                authorization_url=f"{endpoint.rstrip('/')}/api/oauth/{access.service}"
                "/connect?next=/settings/mcp"
            )
        raise HTTPException(
            status_code=409,
            detail=f"MCP server {name!r} signs in through {access.service!r}, per account.",
        )
    try:
        authorization_url = await oauth.begin_connect(
            session,
            name,
            access.url,
            access.redirect_uri,
            account_id=current_account_id.get(),
            identity_mode=identity_mode,
            scopes=access.scopes,
        )
    except OauthConnectError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return ConnectMcpServerResponse(authorization_url=authorization_url)


@router.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback(
    session: SessionDep,
    state: str = "",
    code: str = "",
    error: str = "",
    account: Account = Depends(current_session_account),
) -> HTMLResponse:
    if error:
        pending = await consume_connect(state)
        return render_page(
            "mcp_oauth_callback.html",
            status_code=400,
            name=pending["name"],
            reason=f"it refused the sign-in ({error})",
        )
    try:
        name = await oauth.complete_connect(session, state=state, code=code)
    except OauthConnectError as failure:
        return render_page(
            "mcp_oauth_callback.html", status_code=400, name=failure.name, reason=failure.reason
        )
    # A member's connect must leave the server as an admin set it.
    if account.is_admin:
        await McpServer.set_enabled(session, name, is_enabled=True)
    # druks opened this tab via window.open, so the page may close itself. The text stays
    # for browsers that refuse the close.
    return render_page("mcp_oauth_callback.html", name=name, reason=None)


@router.delete("/{name}/grant", status_code=204, dependencies=[Depends(current_admin_account)])
async def disconnect_mcp_server(session: SessionDep, name: str) -> None:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if not access or not access.is_oauth:
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} is not an OAuth server.")
    if not access.identity_mode:
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} has no grant.")
    account_id = get_grant_account(access.identity_mode, current_account_id.get())
    await _remove_mcp_grant(session, name, account_id)


@router.delete("/{name}/grant/me", status_code=204)
async def disconnect_personal_mcp_server(session: SessionDep, name: str) -> None:
    access = await McpServer.get_access(session, name, current_account_id.get())
    if not access or not access.is_oauth:
        raise HTTPException(status_code=404, detail=f"MCP server {name!r} is not an OAuth server.")
    if access.identity_mode != IdentityMode.PER_USER:
        raise HTTPException(status_code=409, detail=f"MCP server {name!r} takes no personal grant.")
    await _remove_mcp_grant(session, name, current_account_id.get())


async def _remove_mcp_grant(session: AsyncSession, name: str, account_id: str | None) -> None:
    connection = await oauth.get_connection(session, name, account_id)
    if not connection:
        raise HTTPException(
            status_code=404,
            detail=f"MCP server {name!r} has no grant for account {account_id!r}.",
        )
    await oauth.end_connections(session, name, [connection], "user")
