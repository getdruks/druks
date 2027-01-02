import json
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from druks.accounts.dependencies import current_admin_account
from druks.core.templates import render_page
from druks.registry import service_registry
from druks.services.github import GithubApp
from druks.services.github.client import GITHUB_API_URL
from druks.services.slack import Slack
from druks.services.slack.client import SLACK_CREATE_APP_URL
from druks.settings import get_settings

# Mounted by the loader under /api/apps/core, like any app's routes.
router = APIRouter(prefix="/services", tags=["services"])


# Declared before the GitHub routes, whose {slug} segment also matches "slack".
@router.get("/slack/manifest")
async def create_slack_app() -> RedirectResponse:
    query = urlencode({"new_app": 1, "manifest_json": json.dumps(Slack.get_manifest())})
    return RedirectResponse(f"{SLACK_CREATE_APP_URL}?{query}")


@router.get("/microsoft_teams/package", dependencies=[Depends(current_admin_account)])
async def download_teams_app() -> Response:
    # druks.toml can turn the card off.
    service = service_registry.get("microsoft_teams")
    if not service:
        raise HTTPException(status_code=404, detail="No service 'microsoft_teams'.")
    endpoint = get_settings().urls.endpoint.rstrip("/")
    if not endpoint:
        raise HTTPException(
            status_code=409,
            detail="Set urls.endpoint to the base URL the operator's browser reaches druks "
            "at, to download the Teams app.",
        )
    if not await service.is_set_up():
        raise HTTPException(status_code=409, detail=f"Connect {service.title} first.")
    return Response(
        await service.read_package(endpoint),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="druks-teams-app.zip"'},
    )


def get_manifest_service(slug: str) -> type[GithubApp]:
    service = service_registry.get(slug)
    if service and service.manifest:
        return service
    raise HTTPException(status_code=404, detail=f"No service {slug!r} with a manifest.")


@router.get("/{slug}/manifest", response_class=HTMLResponse)
async def create_github_app(slug: str) -> HTMLResponse:
    # GitHub only accepts a manifest via form POST, so this page carries it across.
    service = get_manifest_service(slug)
    settings = get_settings()
    endpoint = settings.urls.endpoint.rstrip("/")
    if not endpoint:
        raise HTTPException(
            status_code=409,
            detail="Set urls.endpoint to the base URL the operator's browser reaches druks "
            "at, to create the GitHub App.",
        )
    manifest = service.get_manifest(endpoint=endpoint, webhook_base=settings.urls.webhook_base)
    return render_page("github_manifest.html", manifest_json=json.dumps(manifest))


@router.get(
    "/{slug}/manifest/callback",
    response_class=HTMLResponse,
    dependencies=[Depends(current_admin_account)],
)
async def github_manifest_callback(slug: str, code: str = "") -> HTMLResponse:
    service = get_manifest_service(slug)
    if not code:
        raise HTTPException(status_code=400, detail="Missing code in the GitHub redirect.")
    async with httpx.AsyncClient() as client:
        converted = await client.post(
            f"{GITHUB_API_URL}/app-manifests/{quote(code, safe='')}/conversions",
            headers={"Accept": "application/vnd.github+json"},
        )
    if converted.is_error:
        # Codes are single-use and expire within the hour; the only fix is a
        # fresh pass through the create page.
        raise HTTPException(
            status_code=400,
            detail="GitHub rejected the creation code — select Create it at GitHub again.",
        )
    app = converted.json()
    row = await service.connect(
        {
            "app_id": str(app["id"]),
            "client_id": app["client_id"],
            "client_secret": app["client_secret"],
            "private_key": app["pem"],
            "webhook_secret": app["webhook_secret"],
        }
    )
    return render_page(
        "github_manifest_callback.html",
        slug=row.identity["slug"],
        # Druks' own install door carries the state the install's sign-in returns with.
        install_url=f"/api/oauth/{slug}/install",
        service=slug,
    )
