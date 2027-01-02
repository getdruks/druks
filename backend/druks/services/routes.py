import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.context import current_account_id
from druks.accounts.dependencies import (
    current_account,
    current_admin_account,
    current_session_account,
)
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.catalog import Catalog
from druks.core.templates import render_page
from druks.manifests.release_files import ReleaseFiles
from druks.manifests.workflow_map import WorkflowMap
from druks.mcp.enums import Credential
from druks.mcp.models import McpServer
from druks.notifications.models import Notification
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.secrets.schemas import ConnectionResponse
from druks.services.base import Service
from druks.services.exceptions import (
    OauthExchangeError,
    OauthPageError,
    ServiceConnectError,
    ServiceManagedError,
    ServiceNotConnectedError,
)
from druks.services.health import list_warnings
from druks.services.oauth import OauthClient, complete_connect, consume_connect
from druks.services.schemas import ServiceResponse
from druks.settings import get_settings
from druks.signals import publish

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/services", tags=["services"])
oauth_router = APIRouter(prefix="/api/oauth", tags=["oauth"])


async def list_service_responses(
    session: AsyncSession, account: Account, services: list[type[Service]]
) -> list[ServiceResponse]:
    """Each of ``services`` as ``account`` sees it on Settings → Connections."""
    people_counts = await VaultSecret.list_service_people_counts(session)
    connections = await VaultSecret.list_owned_by(session, account.id)
    catalog = await Catalog.current(session)
    release = await ReleaseFiles.read_all(session, catalog)
    files = WorkflowMap(release, catalog).list_files_by_service()
    rows = {
        service.slug: await VaultSecret.lookup(
            session, service.secret_kind, Audience.service(service.slug)
        )
        for service in services
    }
    warnings = await list_warnings(rows)
    # The services whose login an MCP server of theirs uses for this account.
    login_services = {
        access.service
        for access in await McpServer.list_access(session, account.id)
        if access.is_enabled and access.credential == Credential.SERVICE_LOGIN
    }
    manager = get_settings().manager.name or None
    responses = []
    for service in services:
        slug = service.slug
        audience = Audience.service(slug)
        row = rows[slug]
        grant = await VaultSecret.get_last_connection(session, audience, None)
        auth = service.Authentication
        client = auth.get_client()
        connected_method = auth.get_connected_method(row, grant) if row else None
        shared_methods = [name for name, _ in auth.get_shared_methods()]
        if connected_method == "sign_in":
            # The card holds the sign-in client in place of its key, so the page draws the
            # service as one that people only sign in to.
            shared_methods = []
        managed = service.is_configured()
        declarations = service.declarations()
        response = {
            "slug": slug,
            "title": service.title,
            "description": service.description,
            "docs": service.docs,
            "logo": f"/api/services/{slug}/logo" if service.get_logo() else None,
            "is_set_up": bool(row),
            "connected": auth.is_connected(row, grant),
            "managed": managed,
            "managed_by": manager if managed else None,
            "facts": row.identity if row else {},
            "saved_secrets": list(row.secrets) if row else [],
            "webhook_secret_stored_in": service.webhook_secret_stored_in,
            "connected_at": row.updated_at if row else None,
            "fields": service.connect_fields(),
            "shared_methods": shared_methods,
            "connected_method": connected_method,
            "methods": {name: list(method.fields) for name, method in auth.get_methods()},
            "create_url": service.get_create_url() or None,
            "returns_credentials": bool(service.manifest),
            "has_install": auth.has_install(),
            "install_url": auth.get_install_url(row) or None,
            "callback_url": service.get_callback_url(),
            "is_oauth": await service.has_sign_in(session),
            "scopes": service.scopes(),
            "scope_apps": {
                scope: sorted({one.owner.name for one in declarations if scope in one.scopes})
                for scope in service.scopes()
            },
            "identity_scopes": client.identity_scopes if client else [],
            "multiple_accounts": client.multiple_accounts if client else True,
            "used_by": sorted(files[slug] | service.list_used_by()),
            "sign_in_apps": service.list_sign_in_apps(),
            "shared_apps": service.list_shared_apps(),
            "connections": [one for one in connections if one.audience == audience],
            "people_count": people_counts.get(audience, 0),
            "grant": grant,
            "uses_company_login": slug in login_services,
        }
        responses.append(ServiceResponse.model_validate(response | warnings[slug]))
    return responses


@router.get("", response_model=list[ServiceResponse], response_model_by_alias=True)
async def list_services(
    session: SessionDep, account: Account = Depends(current_account)
) -> list[ServiceResponse]:
    return await list_service_responses(session, account, list(service_registry.all()))


@router.get("/{slug}/logo", dependencies=[Depends(current_session_account)])
async def get_service_logo(slug: str) -> FileResponse:
    service = service_registry.get(slug)
    if service and (logo := service.get_logo()):
        return FileResponse(
            logo,
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "private, max-age=86400",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )
    raise HTTPException(status_code=404, detail="No logo for this service.")


# Session identity only: an agent PAT never writes the appliance's own credentials.
@router.post("/{slug}", response_model=ServiceResponse, response_model_by_alias=True)
async def connect_service(
    session: SessionDep,
    slug: str,
    payload: dict[str, str],
    account: Account = Depends(current_admin_account),
) -> ServiceResponse:
    service = service_registry.get(slug)
    if not service:
        raise HTTPException(status_code=404, detail=f"No service {slug!r}.")
    try:
        await service.connect(payload)
    except ServiceConnectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    [response] = await list_service_responses(session, account, [service])
    return response


@router.delete("/{slug}", status_code=204, dependencies=[Depends(current_admin_account)])
async def disconnect_service(session: SessionDep, slug: str) -> None:
    service = service_registry.get(slug)
    if not service:
        raise HTTPException(status_code=404, detail=f"No service {slug!r}.")
    if service.is_configured():
        raise ServiceManagedError(slug)
    await service.disconnect(session)


@oauth_router.get("/{slug}/install", dependencies=[Depends(current_admin_account)])
async def install_oauth_service(session: SessionDep, slug: str, next: str = "") -> RedirectResponse:
    """Start an install at the provider."""
    return await _start_oauth_service(session, slug, next=next, install=True)


@oauth_router.get("/{slug}/connect", dependencies=[Depends(current_session_account)])
async def connect_oauth_service(
    session: SessionDep,
    slug: str,
    connection: str = "",
    next: str = "",
) -> RedirectResponse:
    """Start the caller's sign-in at the provider."""
    return await _start_oauth_service(session, slug, connection=connection, next=next)


async def _start_oauth_service(
    session: AsyncSession, slug: str, *, connection: str = "", next: str = "", install: bool = False
) -> RedirectResponse:
    service = service_registry.get(slug)
    if not service or not service.Authentication.get_client():
        raise OauthPageError(f"No OAuth service {slug!r}.", status_code=404)
    authentication = service.Authentication
    has_flow = authentication.has_install() if install else authentication.has_sign_in()
    if not has_flow:
        raise OauthPageError(f"No OAuth service {slug!r}.", status_code=404)
    account_id = current_account_id.get()
    if connection:
        row = await session.get(VaultSecret, connection)
        if not row or row.audience != Audience.service(slug) or row.account_id != account_id:
            raise OauthPageError(f"No connection {connection!r} on {slug!r}.", status_code=404)
    if next and (not next.startswith("/") or next.startswith(("//", "/\\"))):
        # A bare same-origin path only — anything host-shaped is an open redirect.
        raise OauthPageError("next must be a path starting with '/'.", status_code=422)
    callback = service.get_callback_url()
    if not callback:
        raise OauthPageError(
            "The provider redirects the operator's browser back to druks. "
            "Set urls.endpoint to the address druks has in that browser.",
            status_code=409,
        )
    try:
        client = await service.get_oauth_client()
        authorization_endpoint = (
            await service.Authentication.get_install_endpoint() if install else ""
        )
    except ServiceNotConnectedError as error:
        raise OauthPageError(str(error), status_code=409) from error
    install_params: dict[str, str] = {}
    if install and (oauth := service.Authentication.oauth):
        install_params = oauth.install_params
    scopes = () if install else service.scopes()
    url = await client.begin_connect(
        redirect_uri=client.redirect_uri or callback,
        scopes=scopes,
        consent_query=service.Authentication.get_consent_query(scopes),
        context={
            "account_id": account_id,
            "connection_id": connection,
            "next": next,
            "install": install,
        },
        authorization_endpoint=authorization_endpoint,
        extra_authorize_params=install_params,
        extra_token_params=install_params,
    )
    return RedirectResponse(url)


@oauth_router.get("/callback", response_class=HTMLResponse)
# TikTok takes only a redirect URL that ends with a slash.
@oauth_router.get("/callback/", response_class=HTMLResponse)
async def oauth_callback(
    session: SessionDep,
    state: str = "",
    code: str = "",
    error: str = "",
    error_description: str = "",
    installation_id: str = "",
    account: Account = Depends(current_session_account),
) -> Response:
    if error:
        pending = await consume_connect(state)
        reason = f"it refused the sign-in ({error_description or error})"
        logger.warning("%s did not connect: %s", pending["provider"], reason)
        return render_page(
            "service_oauth_callback.html",
            status_code=400,
            service=service_registry.get(pending["provider"]),
            reason=reason,
        )
    if not state or not code:
        raise OauthPageError("Missing state or code in the callback.", status_code=400)
    try:
        return await _complete_consent(
            session, account, state=state, code=code, installation_id=installation_id
        )
    except OauthExchangeError as failure:
        if failure.provider not in service_registry:
            # No flow of a service began with this state, so no page waits for the answer.
            raise
        # An install can fail after it wrote to the card.
        await session.rollback()
        logger.warning("%s did not connect: %s", failure.provider, failure.reason)
        return render_page(
            "service_oauth_callback.html",
            status_code=400,
            service=service_registry.get(failure.provider),
            reason=failure.reason,
        )


async def _complete_consent(
    session: AsyncSession, account: Account, *, state: str, code: str, installation_id: str
) -> Response:
    tokens, pending = await complete_connect(
        state=state, code=code, installation_id=installation_id
    )
    provider = pending["provider"]
    service = service_registry.get(provider)
    if not service:
        # A state begun by another door (an MCP connect) finishes at its own callback.
        raise OauthPageError(f"No OAuth service {provider!r}.", status_code=400)
    if pending["install"]:
        await service.install(session, tokens)
        if service.Authentication.oauth:
            # The app's own grant is the install; nobody signs in.
            return _finish_consent(pending)
    grant = service.Authentication.read_grant(tokens)
    identity = await service.Authentication.get_identity(grant["access_token"])
    granted = grant["scopes"] or pending["scopes"]
    # A grant refreshes through its refresh token. Without one, the access token
    # never expires and is the grant itself.
    refresh_token = grant["refresh_token"]
    kept = {} if refresh_token else {"access_token": grant["access_token"]}
    connection_id = pending["connection_id"]
    # Reconsent names an existing row by id; a declared identity key
    # matches a fresh sign-in to one. Both make a revoked row live again.
    row = None
    if connection_id:
        row = await session.get(VaultSecret, connection_id)
        if not row:
            raise OauthPageError(
                "The connection was removed while consent was open.", status_code=400
            )
    elif (key := service.Authentication.get_client().identity_key) and (value := identity.get(key)):
        row = await VaultSecret.get_for_identity(
            session, Audience.service(provider), pending["account_id"], key, value
        )
    reconsent = bool(row)
    if row:
        await row.reconnect(
            refresh_token=refresh_token, scopes=granted, identity=identity, secrets=kept
        )
        # A token kept before this consent must not serve the new one.
        await OauthClient(provider=provider).evict_access_token(session, row.id)
    else:
        row = await VaultSecret.connect(
            session,
            Audience.service(provider),
            account_id=pending["account_id"],
            refresh_token=refresh_token,
            scopes=granted,
            identity=identity,
            secrets=kept,
        )
    if not service.Authentication.get_client().multiple_accounts:
        await row.revoke_others("replaced")
    await Notification.resolve_notices(session, account=account, subscription_id=row.id)
    await publish(
        session,
        "oauth.connected",
        provider=provider,
        connection_id=row.id,
        account_id=row.account_id,
        reconsent=reconsent,
    )
    return _finish_consent(pending)


def _finish_consent(pending: dict) -> Response:
    if pending["next"]:
        return RedirectResponse(pending["next"])
    return render_page(
        "service_oauth_callback.html",
        service=service_registry.get(pending["provider"]),
        reason=None,
    )


@oauth_router.get(
    "/connections",
    dependencies=[Depends(current_session_account)],
    response_model=list[ConnectionResponse],
    response_model_by_alias=True,
)
async def list_connections(session: SessionDep) -> list[VaultSecret]:
    return await VaultSecret.list_owned_by(session, current_account_id.get())


@oauth_router.put(
    "/connections/{connection_id}/apps",
    dependencies=[Depends(current_session_account)],
    response_model=ConnectionResponse,
    response_model_by_alias=True,
)
async def set_connection_apps(
    session: SessionDep, connection_id: str, apps: Annotated[list[str], Body(embed=True)]
) -> VaultSecret:
    """Set the apps and the Workflow files that the caller lets run on a sign-in of
    theirs, and publish ``oauth.apps_changed``."""
    row = await session.get(VaultSecret, connection_id)
    if not row or row.kind != SecretKind.OAUTH or row.account_id != current_account_id.get():
        raise HTTPException(status_code=404, detail=f"No connection {connection_id!r}.")
    service = service_registry.get(row.audience_name)
    usable = service.list_sign_in_apps() if service else []
    if unknown := sorted(set(apps) - set(usable)):
        raise HTTPException(
            status_code=422,
            detail=f"A sign-in to {row.audience_name} does not run {', '.join(unknown)}. Name "
            f"one of these apps or Workflow files: {', '.join(usable) or 'none'}.",
        )
    row.apps = sorted(set(apps))
    await publish(
        session,
        "oauth.apps_changed",
        provider=row.audience_name,
        connection_id=row.id,
        account_id=row.account_id,
        apps=row.apps,
    )
    return row


@oauth_router.delete(
    "/connections/{connection_id}",
    status_code=204,
    dependencies=[Depends(current_session_account)],
)
async def disconnect_connection(session: SessionDep, connection_id: str) -> None:
    row = await session.get(VaultSecret, connection_id)
    if not row or row.kind != SecretKind.OAUTH or row.account_id != current_account_id.get():
        raise HTTPException(status_code=404, detail=f"No connection {connection_id!r}.")
    if row.is_live:
        await row.revoke("user")
    else:
        row.revoked_reason = "user"
    await Notification.resolve_notices(session, account=None, subscription_id=row.id)
