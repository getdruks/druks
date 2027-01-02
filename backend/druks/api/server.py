import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastmcp.utilities.lifespan import combine_lifespans
from starlette.datastructures import MutableHeaders
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from druks.accounts.dependencies import current_account, resolve_single_operator
from druks.accounts.exceptions import AuthConfigurationError
from druks.accounts.routes import router as auth_router
from druks.agents.models import Agent
from druks.agents.routes import media_router as agents_media_router
from druks.agents.routes import router as agents_router
from druks.api.artifacts import router as artifacts_router
from druks.api.dashboard import router as dashboard_router
from druks.api.dependencies import commit_before_response
from druks.api.exceptions import (
    AgentApiError,
    VersionMismatchError,
    WorkerUnavailableError,
)
from druks.api.forwarding import forward
from druks.api.runs import router as runs_router
from druks.api.subjects import router as subjects_router
from druks.api.transcripts import router as transcripts_router
from druks.apps.loader import load, load_installed_apps, mount_platform_apps
from druks.apps.routes import router as apps_router
from druks.browser.exceptions import BrowserApiError
from druks.browser.recording_routes import router as browser_recordings_router
from druks.browser.routes import agent_browser_router
from druks.browser.routes import router as browser_profiles_router
from druks.catalog import writer
from druks.catalog.exceptions import CatalogMissingError, NoReleaseError, ReleaseMovedError
from druks.catalog.models import CatalogRecord
from druks.chat.channels.calls.exceptions import CallsLinkError
from druks.chat.channels.whatsapp.exceptions import WahaError, WhatsAppLinkError
from druks.chat.dependencies import current_conversation
from druks.chat.sockets import router as chat_sockets_router
from druks.core.templates import render_page
from druks.database import (
    configure_session,
    create_async_engine_from_url,
    session_scope,
)
from druks.durable import deliveries  # noqa: F401  # registers the workflow of the signals
from druks.durable.engine import (
    configure_engine,
    init_dbos,
    launch,
    list_workflow_names,
    shutdown,
)
from druks.durable.exceptions import AgentCallNotFound
from druks.events.routes import router as events_router
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError
from druks.files.routes import external_router as files_external_router
from druks.files.routes import router as files_router
from druks.harnesses import connections
from druks.harnesses.exceptions import AgentConfigError, CatalogError
from druks.harnesses.routes import router as providers_router
from druks.inbox.routes import router as inbox_router
from druks.lessons.routes import router as lessons_router
from druks.manifests.exceptions import BuildFailedError, ManifestError, RowRefusedError
from druks.manifests.pointer import ReleaseHeader, pointer
from druks.manifests.routes import router as workflows_router
from druks.manifests.tables import check_file_tables
from druks.mcp.catalog import load_mcp_catalog
from druks.mcp.gateway import exceptions as gate_errors
from druks.mcp.gateway.routes import router as gateway_router
from druks.mcp.routes import router as mcp_router
from druks.mcp.server import create_mcp_app, set_agent_tools
from druks.notifications.routes import external_router as notifications_external_router
from druks.notifications.routes import router as notifications_router
from druks.redis import close_client
from druks.registry import iter_apps, seal
from druks.sandbox.routes import agent_rig_router
from druks.sandbox.routes import router as secrets_router
from druks.schedules.routes import router as schedules_router
from druks.services.base import Service
from druks.services.exceptions import OauthPageError, ServiceManagedError, ServiceNotConnectedError
from druks.services.routes import oauth_router
from druks.services.routes import router as service_identities_router
from druks.services.twilio.exceptions import TwilioError
from druks.settings import (
    Settings,
    configure_settings,
    ensure_data_dirs,
    get_settings,
    load_settings,
    setup_logging,
)
from druks.teams.routes import router as teams_router
from druks.tracing import init_tracing, instrument_app
from druks.ui.exceptions import PageReadError
from druks.user_settings.routes import router as settings_router
from druks.webhooks import router as webhooks_router
from druks.workflows import get_file_entry, get_file_tick

from .routes import router as health_router


def configure_state(app: FastAPI, settings: Settings) -> None:
    ensure_data_dirs(settings)
    app.state.engine = create_async_engine_from_url(settings.database_url.get_secret_value())
    # Bind the ambient (``scoped_session``) factory to this engine so
    # request handlers can use ``db_session()`` without per-call setup.
    configure_session(app.state.engine)
    # Steps run on the serving loop. They share the request pool.
    configure_engine(app.state.engine)


async def start_worker(app: FastAPI) -> None:
    """Launch DBOS, so that this process runs the workflows and the schedules. Each write
    that a start makes is here too, because there is one worker."""
    # A page and a run must not read a table that does not match its App file. No start
    # changes a table; only druks init-db does.
    async with app.state.engine.connect() as connection:
        await connection.run_sync(check_file_tables)
    # Everything after this reads the catalog. druks init-db wrote it for web, which loads
    # nothing that a catalog describes. druks.toml or a package can be another one since.
    async with session_scope(app.state.engine) as session:
        await writer.install(session, app)
    await pointer.follow()
    # Before DBOS launches, because a recovered workflow reads a card, a provider key or an
    # agent at once.
    async with session_scope(app.state.engine) as session:
        await Service.sync_configuration(session)
        await connections.sync_configuration(session)
    async with session_scope(app.state.engine) as session:
        await Agent.load_files(session)
    # DBOS.launch() recovers each live run at once, also one of a file that went away. The read
    # ends before the launch, which can change the tables of DBOS.
    async with session_scope(app.state.engine) as session:
        kinds = await CatalogRecord.list_file_kinds(session)
    # A Python class can have the kind of an earlier file.
    for kind in {*kinds} - list_workflow_names():
        get_file_entry(kind)
        get_file_tick(kind)
    init_dbos()
    await launch()
    # Each app converges its own runtime state (e.g. schedules) here, after
    # DBOS is live. Druks logs a failing hook and goes on. One app cannot stop the
    # boot.
    for registered_app in iter_apps():
        try:
            await registered_app.on_startup()
        except Exception:
            logging.getLogger(__name__).exception("app %r on_startup failed", registered_app.name)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Tests pre-populate the engine before lifespan fires, and drive DBOS through their own
    # fixtures. Production creates its engine here from the settings that assembled this API.
    created_engine = None
    if not hasattr(app.state, "engine"):
        settings = get_settings()
        configure_state(app, settings)
        created_engine = app.state.engine
        # The default-server catalog mounts before DBOS launches, because a recovered
        # workflow can deliver MCP servers at once. A bad catalog stops boot here,
        # loudly. (The suite loads it from a conftest fixture.)
        load_mcp_catalog(settings.mcp_catalog_path)
        if settings.identity.mode == "none":
            # A drifted none-mode install (more than one operator account) must
            # refuse at boot, not per request. The per-request resolver repeats
            # the check for drift that happens while Druks runs.
            async with session_scope(app.state.engine) as session:
                await resolve_single_operator(session)
        if settings.role == "worker":
            await start_worker(app)
        listener = asyncio.create_task(pointer.listen())

    try:
        yield
    finally:
        if created_engine:
            listener.cancel()
        shutdown()
        if created_engine:
            await created_engine.dispose()
        await close_client()


def _mcp_lifespan(app: FastAPI) -> AbstractAsyncContextManager:
    # FastAPI never runs the lifespan of a plain route. The lifespan of the endpoint
    # builds its session manager. The binding is late, because the endpoint derives
    # from the assembled app further down.
    return mcp_app.lifespan(app)


settings = load_settings()
configure_settings(settings)
# uvicorn configures its loggers before it imports this module and logs the start of
# the server after. The web process takes them over here.
setup_logging(settings)
# This runs before DBOS launches. DBOS spans its workflows on the provider that this sets.
init_tracing(settings)
if settings.role == "worker":
    load_installed_apps()
else:
    seal()

app = FastAPI(
    title="Druks",
    lifespan=combine_lifespans(lifespan, _mcp_lifespan) if settings.role == "worker" else lifespan,
    dependencies=[Depends(commit_before_response, scope="function")],
    # The document names the routes of the installed apps, so web forwards it and its pages.
    openapi_url="/openapi.json" if settings.role == "worker" else None,
)
instrument_app(app)


@app.exception_handler(HTTPException)
async def _http_exception_handler(request: Request, error: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"error": f"HTTP_{error.status_code}", "detail": error.detail},
        headers=error.headers,
    )


# The one error shape of the agent surface. The messages are for the caller. The
# handler never serializes tracebacks or internals.
@app.exception_handler(AgentApiError)
async def _agent_api_error_handler(request: Request, error: AgentApiError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"code": error.code, "message": str(error), "retryable": error.retryable},
    )


# The engine reports a missing agent call in its own words. Here it becomes the
# wire error of the agent surface, serialized like every other one.
@app.exception_handler(AgentCallNotFound)
async def _agent_call_not_found_handler(request: Request, error: AgentCallNotFound) -> JSONResponse:
    return await _agent_api_error_handler(
        request, gate_errors.AgentCallNotFound(error.agent_call_id)
    )


# A missing subject is a 404 here, as it is on the platform's own subject reads.
@app.exception_handler(ObjectNotFound)
async def _object_not_found_handler(request: Request, error: ObjectNotFound) -> JSONResponse:
    return await _http_exception_handler(request, HTTPException(404, str(error)))


@app.exception_handler(ValidationError)
async def _validation_error_handler(request: Request, error: ValidationError) -> JSONResponse:
    return await _http_exception_handler(request, HTTPException(422, str(error)))


# The refusal of a row names its status. Its detail is a text, or the list that marks the
# value of a form.
@app.exception_handler(RowRefusedError)
async def _row_refused_handler(request: Request, error: RowRefusedError) -> JSONResponse:
    return await _http_exception_handler(request, HTTPException(error.status_code, error.detail))


# The refusals of a Workflow file that an admin saves or removes, one on each line.
@app.exception_handler(ManifestError)
async def _manifest_error_handler(request: Request, error: ManifestError) -> JSONResponse:
    refusals = "\n".join(refusal.page_text for refusal in error.refusals)
    return await _http_exception_handler(request, HTTPException(422, refusals))


@app.exception_handler(BuildFailedError)
async def _build_failed_handler(request: Request, error: BuildFailedError) -> JSONResponse:
    return await _http_exception_handler(request, HTTPException(500, str(error)))


@app.exception_handler(ReleaseMovedError)
async def _release_moved_handler(request: Request, error: ReleaseMovedError) -> JSONResponse:
    return await _http_exception_handler(request, HTTPException(409, str(error)))


@app.exception_handler(PermissionDenied)
async def _permission_denied_handler(request: Request, error: PermissionDenied) -> JSONResponse:
    return await _http_exception_handler(request, HTTPException(403, str(error)))


@app.exception_handler(PageReadError)
async def _page_read_error_handler(request: Request, error: PageReadError) -> JSONResponse:
    logging.getLogger(__name__).exception("page read failed: %s", error)
    return JSONResponse(status_code=500, content={"error": "PAGE_FAILED", "detail": str(error)})


# Auth-mode drift (e.g. none mode grew a second operator account) is an
# operator problem, not a caller problem. The handler logs it loudly and answers 503.
@app.exception_handler(AuthConfigurationError)
async def _auth_configuration_handler(
    request: Request, error: AuthConfigurationError
) -> JSONResponse:
    logging.getLogger(__name__).error("auth configuration failure: %s", error)
    return JSONResponse(status_code=503, content={"error": "HTTP_503", "detail": str(error)})


@app.exception_handler(WorkerUnavailableError)
async def _worker_unavailable_handler(
    request: Request, error: WorkerUnavailableError
) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"error": "WORKER_UNAVAILABLE", "state": error.state, "detail": str(error)},
        headers={"Retry-After": "2"},
    )


@app.exception_handler(VersionMismatchError)
async def _version_mismatch_handler(request: Request, error: VersionMismatchError) -> JSONResponse:
    return JSONResponse(
        status_code=503, content={"error": "VERSION_MISMATCH", "detail": str(error)}
    )


# ``druks init-db`` and each start of the worker write the catalog. web has none of a build or
# a druks.toml that neither of them ran with yet.
@app.exception_handler(CatalogMissingError)
@app.exception_handler(NoReleaseError)
async def _catalog_missing_handler(
    request: Request, error: CatalogMissingError | NoReleaseError
) -> JSONResponse:
    return await _worker_unavailable_handler(request, WorkerUnavailableError("starting"))


# A route that resolves a service identity that is not connected raises this,
# directly or through a workflow dispatch. One map here turns it into a 409. No entry
# point carries its own catch.
@app.exception_handler(ServiceNotConnectedError)
async def _service_not_connected_handler(
    request: Request, error: ServiceNotConnectedError
) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


@app.exception_handler(ServiceManagedError)
async def _service_managed_handler(request: Request, error: ServiceManagedError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


# A full-page browser navigation reaches the connect and callback doors. A failure
# there renders an operator page, not the JSON envelope that every fetch gets.
@app.exception_handler(OauthPageError)
async def _oauth_page_error_handler(request: Request, error: OauthPageError) -> HTMLResponse:
    # The page reaches only the browser that opened it. The query of a callback holds the
    # code and the state, so the line names the path, not the URL.
    logging.getLogger(__name__).warning(
        "oauth page failure: %s %s: %s", error.status_code, request.url.path, error
    )
    return render_page(
        "service_oauth_error.html", message=str(error), status_code=error.status_code
    )


@app.exception_handler(WhatsAppLinkError)
async def _whatsapp_link_handler(request: Request, error: WhatsAppLinkError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


@app.exception_handler(WahaError)
async def _waha_error_handler(request: Request, error: WahaError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"error": "HTTP_502", "detail": str(error)})


@app.exception_handler(CallsLinkError)
async def _calls_link_handler(request: Request, error: CallsLinkError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"error": "HTTP_409", "detail": str(error)})


@app.exception_handler(TwilioError)
async def _twilio_error_handler(request: Request, error: TwilioError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"error": "HTTP_502", "detail": str(error)})


@app.exception_handler(CatalogError)
async def _catalog_error_handler(request: Request, error: CatalogError) -> JSONResponse:
    detail = f"The provider directory is unreachable: {error.tag}."
    return JSONResponse(status_code=503, content={"error": "HTTP_503", "detail": detail})


@app.exception_handler(AgentConfigError)
async def _profile_settings_handler(request: Request, error: AgentConfigError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": "HTTP_422", "detail": str(error)})


# Browser routes raise their typed error and let this name the status. No route
# maps a status by hand.
@app.exception_handler(BrowserApiError)
async def _browser_api_error_handler(request: Request, error: BrowserApiError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"error": f"HTTP_{error.status_code}", "detail": str(error)},
    )


@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(
    request: Request,
    error: RequestValidationError,
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": "VALIDATION_ERROR",
            "detail": [
                {
                    "loc": list(problem.get("loc", [])),
                    "msg": problem.get("msg", ""),
                    "type": problem.get("type", ""),
                }
                for problem in error.errors()
            ],
        },
    )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(
    request: Request,
    error: Exception,
) -> JSONResponse:
    # Never leak internal error text in the body. Log it and return a generic
    # envelope. Operators read the traceback from the process log. Clients get a
    # stable, scannable code.
    logging.getLogger(__name__).exception(
        "Unhandled exception in %s %s",
        request.method,
        request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content={"error": "INTERNAL_ERROR", "detail": "Internal server error"},
    )


# Platform-core routers, mounted by hand at their own prefixes. load() finds the app
# routers (core, software_factory, usage, …) and mounts them under /api/apps/<app>. /api
# sits behind the identity gate, except the identity and connection surface and the
# health probe. /_external routes carry their own authentication. /media serves agent
# pictures at a public address. The boundary test pins the split. The auth and
# harness-connection routers mount ungated, because each of their routes carries its
# own resolver (capability management admits only the session identity). The secrets
# router authenticates a box's grant bearer and nothing else.
_identity_gate = [Depends(current_account), Depends(current_conversation)]
app.include_router(health_router)
# These go before the webhook catch-all ({hook_path:path}), because the declaration
# order is the match order.
app.include_router(files_external_router)
app.include_router(notifications_external_router)
app.include_router(auth_router)
app.include_router(teams_router)
app.include_router(workflows_router)
app.include_router(agents_router)
app.include_router(lessons_router)
app.include_router(agents_media_router)
app.include_router(providers_router)
app.include_router(browser_profiles_router)
app.include_router(browser_recordings_router)
app.include_router(agent_browser_router, dependencies=_identity_gate)
app.include_router(settings_router, dependencies=_identity_gate)
app.include_router(apps_router, dependencies=_identity_gate)
app.include_router(mcp_router, dependencies=_identity_gate)
app.include_router(notifications_router, dependencies=_identity_gate)
app.include_router(events_router, dependencies=_identity_gate)
app.include_router(runs_router, dependencies=_identity_gate)
app.include_router(schedules_router, dependencies=_identity_gate)
app.include_router(dashboard_router, dependencies=_identity_gate)
app.include_router(inbox_router, dependencies=_identity_gate)
app.include_router(subjects_router, dependencies=_identity_gate)
app.include_router(gateway_router, dependencies=_identity_gate)
app.include_router(artifacts_router, dependencies=_identity_gate)
app.include_router(transcripts_router, dependencies=_identity_gate)
app.include_router(files_router, dependencies=_identity_gate)
app.include_router(chat_sockets_router)
if settings.role == "worker":
    app.include_router(webhooks_router)
    app.include_router(secrets_router)
    app.include_router(agent_rig_router, dependencies=_identity_gate)
    app.include_router(service_identities_router, dependencies=_identity_gate)
    app.include_router(oauth_router, dependencies=_identity_gate)
    load(app)
    # Tools derive from every route tagged "agent". The endpoint composes after load().
    # The tagged routes of an app then join tools/list too.
    mcp_app = create_mcp_app(app)
    # A bare Route at exactly /mcp, because a Mount answers 307 to the no-slash path.
    # It authenticates its own tokens outside the identity gate.
    app.router.routes.extend(route for route in mcp_app.routes if route.path != "/mcp")
    app.router.routes.append(
        Route("/mcp", mcp_app, methods=["POST", "DELETE"], include_in_schema=False)
    )
else:
    set_agent_tools(app, mount_platform_apps(app))
    # What web has no route for, because an installed app or the class of a service answers
    # it. The worker also answers a path under these that nothing serves.
    app.router.routes.extend(
        Route(path, forward, include_in_schema=False)
        for path in (
            "/api/apps/{path:path}",
            "/app/{path:path}",
            "/api/workflows/{name}/start",
            "/api/services",
            "/api/services/{path:path}",
            "/api/oauth/{path:path}",
            "/api/secrets/{path:path}",
            "/api/rig",
            "/api/rig/{path:path}",
            "/_external/{path:path}",
            "/mcp",
            "/mcp/{path:path}",
            "/.well-known/oauth-protected-resource/mcp",
            "/.well-known/oauth-authorization-server/mcp",
            "/openapi.json",
            "/docs",
            "/docs/oauth2-redirect",
            "/redoc",
        )
    )


# Unknown API paths must return JSON, never the SPA's index.html.
@app.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    include_in_schema=False,
)
async def api_not_found(path: str) -> None:
    raise HTTPException(status_code=404, detail=f"Unknown API path: /api/{path}")


# An unknown MCP path must not reach the SPA's index.html.
@app.api_route(
    "/mcp/{path:path}",
    methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    include_in_schema=False,
)
async def mcp_not_found(path: str) -> None:
    raise HTTPException(status_code=404, detail=f"Unknown MCP path: /mcp/{path}")


# The repo root in a checkout, /app in the backend image. Both put the built SPA at
# <root>/dist (vite's outDir).
_SPA_DIST = Path(__file__).resolve().parents[3] / "dist"


def serve_spa(app: FastAPI, dist: Path = _SPA_DIST) -> None:
    """Serve the platform's own dashboard the way Druks serves an app's ``dist/``.
    FastAPI serves both from low-priority frontend routes. Every API path wins over
    them. Every app frontend registers earlier and also wins. An unknown path falls
    back to index.html for client-side routing. The index.html fallback needs a
    navigation request with an ``Accept: text/html`` header. A bare pip install
    ships no SPA build. Without a build, the API serves JSON only."""
    if (dist / "index.html").is_file():
        app.frontend("/", directory=dist)


class SpaCacheControl:
    """Cache policy for the served frontends, the SPA and an app's dist/. It lives
    with their server, not the edge proxy. Vite fingerprints every asset filename
    (index-<hash>.js). The content of an asset URL never changes. The browser caches
    it forever. index.html is the entry point with no fingerprint. Without
    ``no-cache``, the browser caches it by heuristics and keeps old bundles after a
    deploy. ``no-cache`` caches and always revalidates. The ETag makes that a cheap
    304.

    The class is pure ASGI, not BaseHTTPMiddleware. The SSE streams then pass through
    untouched."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        # The SPA's /assets/* and an app's /app/<name>/assets/*. Never /api/*, whose
        # responses must not inherit the cache policy of a frontend.
        fingerprinted = path.startswith("/assets/") or (
            path.startswith("/app/") and "/assets/" in path
        )

        async def send_with_cache_policy(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] == 200:
                headers = MutableHeaders(scope=message)
                html = headers.get("content-type", "").startswith("text/html")
                if fingerprinted:
                    headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
                elif html or path.startswith("/app/"):
                    # Like index.html, the entry.js and style.css of an app dist keep
                    # their names across upgrades, because the name is the import
                    # contract of the shell. Their content changes. The browser
                    # always revalidates them.
                    headers.setdefault("Cache-Control", "no-cache")
            await send(message)

        await self.app(scope, receive, send_with_cache_policy)


serve_spa(app)
app.add_middleware(SpaCacheControl)
app.add_middleware(ReleaseHeader)
