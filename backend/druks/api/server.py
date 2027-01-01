import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastmcp.utilities.lifespan import combine_lifespans
from sqlalchemy import text
from starlette.datastructures import MutableHeaders
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from druks.accounts.dependencies import current_account, resolve_single_operator
from druks.accounts.routes import router as auth_router
from druks.agents.models import Agent
from druks.agents.routes import media_router as agents_media_router
from druks.agents.routes import router as agents_router
from druks.api.artifacts import router as artifacts_router
from druks.api.dashboard import router as dashboard_router
from druks.api.dependencies import commit_before_response
from druks.api.errors import add_error_handlers
from druks.api.runs import router as runs_router
from druks.api.subjects import router as subjects_router
from druks.api.transcripts import router as transcripts_router
from druks.app_server.actions import configure_apps_engine
from druks.app_server.constants import RETRY_SOON, STARTING, UNKNOWN_API_PATH
from druks.app_server.exceptions import AppServerDownError
from druks.app_server.install import install as apps_install
from druks.app_server.install.connection import (
    connect_running_app_server,
    declare_watchers,
    is_waiting_for_app_server,
    read_app_server,
    read_app_server_manifest,
    set_workflow_files,
)
from druks.app_server.install.database import set_app_server_password, set_tables_password
from druks.app_server.install.secrets import router as app_server_secrets_router
from druks.app_server.routes import add_openapi_documents
from druks.apps.loader import load, load_installed_apps
from druks.apps.routes import router as apps_router
from druks.browser.recording_routes import router as browser_recordings_router
from druks.browser.routes import agent_browser_router
from druks.browser.routes import router as browser_profiles_router
from druks.chat.dependencies import current_conversation
from druks.chat.sockets import router as chat_sockets_router
from druks.database import (
    configure_session,
    create_async_engine_from_url,
    session_scope,
)
from druks.durable.constants import FILE_CHANGED_FAILURE
from druks.durable.engine import (
    configure_engine,
    get_dbos_client,
    init_dbos,
    launch,
    remove_task_schedule,
    shutdown,
)
from druks.durable.models import Run
from druks.events.routes import router as events_router
from druks.files.routes import external_router as files_external_router
from druks.files.routes import router as files_router
from druks.harnesses import connections
from druks.harnesses.routes import router as providers_router
from druks.inbox.routes import router as inbox_router
from druks.lessons.routes import router as lessons_router
from druks.manifests.routes import router as workflows_router
from druks.manifests.tables import check_file_tables
from druks.mcp.catalog import load_mcp_catalog
from druks.mcp.gateway.routes import router as gateway_router
from druks.mcp.routes import router as mcp_router
from druks.notifications.routes import external_router as notifications_external_router
from druks.notifications.routes import router as notifications_router
from druks.redis import close_client
from druks.registry import iter_apps
from druks.sandbox.routes import agent_rig_router
from druks.sandbox.routes import router as secrets_router
from druks.schedules.routes import router as schedules_router
from druks.services.base import Service
from druks.services.routes import oauth_router
from druks.services.routes import router as service_identities_router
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
from druks.user_settings.routes import router as settings_router
from druks.webhooks import router as webhooks_router
from druks.workflows import register_live_kinds, register_live_ticks

from .routes import router as health_router


def configure_state(app: FastAPI, settings: Settings) -> None:
    ensure_data_dirs(settings)
    app.state.engine = create_async_engine_from_url(settings.database_url.get_secret_value())
    # Bind the ambient (``scoped_session``) factory to this engine so
    # request handlers can use ``db_session()`` without per-call setup.
    configure_session(app.state.engine)
    # Steps run on the serving loop. They share the request pool.
    configure_engine(app.state.engine)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Tests pre-populate the engine before lifespan fires. Production creates
    # its engine here from the settings that assembled this API.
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
        # This runs before DBOS launches, because a recovered workflow reads a card or a
        # provider key at once.
        async with session_scope(app.state.engine) as session:
            await Service.sync_configuration(session)
            await connections.sync_configuration(session)
        # Before DBOS launches: a recovered run must not read a table that does not
        # match its App file. web changes no table; only druks init-db does.
        async with app.state.engine.connect() as connection:
            await connection.run_sync(check_file_tables)
        async with session_scope(app.state.engine) as session:
            await Agent.load_files(session)
        if settings.app_server_image:
            async with app.state.engine.begin() as connection:
                await connection.run_sync(set_app_server_password, settings)
                await connection.run_sync(set_tables_password, settings)
            apps_engine = create_async_engine_from_url(
                settings.apps_database_url.get_secret_value()
            )
            configure_apps_engine(apps_engine)
        # DBOS runs embedded here. This process serves HTTP and also executes
        # durable workflows. Tests pre-populate app.state.engine and never reach
        # here. They drive DBOS through their own fixtures.
        # DBOS.launch() recovers each live run at once, so a run of a file that changed
        # is cancelled before it. The client cancels with no launch, and DBOS recovers
        # and dequeues no cancelled run. The first launch makes the tables of DBOS, so a
        # new database has none, and no run. Each read ends before the launch, which
        # can change those tables.
        async with session_scope(app.state.engine) as session:
            changed = []
            # Web learns the workflows of the files from the app server. Until it is connected,
            # each run of a file looks changed, and this would cancel all of them.
            # ensure_app_server() cancels the changed runs after it connects.
            if not is_waiting_for_app_server() and await session.scalar(
                text("SELECT to_regclass('dbos.workflow_status')")
            ):
                changed = [run.id for run in await Run.list_changed(session)]
        for run_id in changed:
            await get_dbos_client().cancel_workflow_async(run_id)
        init_dbos()
        if is_waiting_for_app_server():
            # DBOS leaves a run where it is when it finds no workflow of its name. With
            # this, such a run waits for the app server that declares its workflow.
            async with session_scope(app.state.engine) as session:
                if await session.scalar(text("SELECT to_regclass('dbos.workflow_status')")):
                    register_live_kinds(await Run.list_live_kinds(session))
                    register_live_ticks(await Run.list_live_ticks(session))
        await launch()
        # Run.cancel() needs the launched DBOS. Its DBOS cancel finds the run cancelled
        # already, and the rest records the failure and tells the person.
        async with session_scope(app.state.engine) as session:
            for run_id in changed:
                run = await session.get_one(Run, run_id)
                await run.cancel(failure=FILE_CHANGED_FAILURE)
        # Each app converges its own runtime state (e.g. schedules) here, after
        # DBOS is live. Druks logs a failing hook and goes on. One app cannot stop the
        # boot.
        for registered_app in iter_apps():
            try:
                await registered_app.on_startup()
            except Exception:
                logging.getLogger(__name__).exception(
                    "app %r on_startup failed", registered_app.name
                )
        if settings.app_server_image:
            # A new app server asks web for its secrets, and web answers no request before this
            # ends. So the check of the app server runs beside the first requests. The state
            # keeps the task, which has no other reference.
            app.state.app_server_check = asyncio.create_task(apps_install.ensure_app_server(app))

    try:
        yield
    finally:
        shutdown()
        if created_engine:
            await created_engine.dispose()
            if settings.app_server_image:
                await apps_engine.dispose()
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
_manifests = load_installed_apps(has_app_server=bool(settings.app_server_image))

app = FastAPI(
    title="Druks",
    lifespan=combine_lifespans(lifespan, _mcp_lifespan),
    dependencies=[Depends(commit_before_response, scope="function")],
)
instrument_app(app)


add_error_handlers(app)

# Platform-core routers, mounted by hand at their own prefixes. load() finds the app
# routers (core, software_factory, usage, …) and mounts them under /api/<app>. /api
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
app.include_router(webhooks_router)
app.include_router(auth_router)
app.include_router(teams_router)
app.include_router(workflows_router)
app.include_router(agents_router)
app.include_router(lessons_router)
app.include_router(agents_media_router)
app.include_router(providers_router)
app.include_router(secrets_router)
app.include_router(app_server_secrets_router)
app.include_router(apps_install.router)
app.include_router(browser_profiles_router)
app.include_router(browser_recordings_router)
app.include_router(agent_browser_router, dependencies=_identity_gate)
app.include_router(agent_rig_router, dependencies=_identity_gate)
app.include_router(settings_router, dependencies=_identity_gate)
app.include_router(apps_router, dependencies=_identity_gate)
app.include_router(service_identities_router, dependencies=_identity_gate)
app.include_router(oauth_router, dependencies=_identity_gate)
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
load(app)
if settings.app_server_image:
    # The documents of the app server join the one of web below the names that the tools get, so
    # the join is in place before ``create_mcp_app``, also when no app server is connected yet.
    add_openapi_documents(app, {})
    if _app_server := read_app_server(settings):
        try:
            _app_server_manifest = read_app_server_manifest(settings, _app_server)
        except AppServerDownError as error:
            # The check after the start connects an app server, and each run waits for it.
            logging.getLogger(__name__).warning(
                "The app server does not answer at the start of Druks: %s", error
            )
        else:
            # The apps of the app server that runs, before web builds its tools and DBOS recovers
            # the runs.
            connect_running_app_server(app, settings, _app_server, _app_server_manifest)
            set_workflow_files(_manifests)
            declare_watchers(_manifests)
else:
    # These tasks do the work of an app server, and each tick saves a row. The import is here
    # because load() declares the App class that the tasks need.
    from druks.core import tasks as core_tasks

    for _task in (core_tasks.do_remaining_actions, core_tasks.reap_webhook_receipts):
        remove_task_schedule(_task.name)

# Tools derive from every route tagged "agent". The endpoint composes after load().
# The tagged routes of an app then join tools/list too.
from druks.mcp.server import create_mcp_app  # noqa: E402

# A bare Route at exactly /mcp, because a Mount answers 307 to the no-slash path.
# It authenticates its own tokens outside the identity gate.
mcp_app = create_mcp_app(app)
app.router.routes.extend(route for route in mcp_app.routes if route.path != "/mcp")
app.router.routes.append(
    Route("/mcp", mcp_app, methods=["POST", "DELETE"], include_in_schema=False)
)


# Unknown API paths must return JSON, never the SPA's index.html.
@app.api_route(
    UNKNOWN_API_PATH,
    methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    include_in_schema=False,
)
async def api_not_found(path: str) -> None:
    if is_waiting_for_app_server():
        # The path can be the route of an app that the app server declares in a moment.
        raise HTTPException(status_code=503, detail=STARTING, headers=RETRY_SOON)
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
