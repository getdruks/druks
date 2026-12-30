"""The install of the manifests folder with no restart. Core starts a new app server and gives
it the files. Then core changes the tables, and the running web uses the new app server.
``druks apps install`` calls the route of this module."""

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from fastapi.dependencies import models as fastapi_models
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import NullPool
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from uuid_utils.compat import uuid7

from druks import registry, workflows
from druks.apps import App
from druks.durable import engine as durable_engine
from druks.durable.constants import FILE_CHANGED_FAILURE
from druks.durable.exceptions import FatalError
from druks.durable.models import Run
from druks.locks import lock
from druks.manifests import loader as manifest_loader
from druks.manifests import spec, watchers
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError, TableChangeError
from druks.mcp.server import check_agent_tools, refresh_tools
from druks.settings import Settings, get_settings, list_disabled_apps

from . import constants, hosts, packages, secrets, signature
from . import tables as app_tables
from .apps import connect_app_server, declare_apps
from .client import AppServerClient
from .database import get_tables_url
from .events import connect_events, disconnect_events
from .exceptions import AppServerDownError, InstallError

logger = logging.getLogger(__name__)

# How long a new app server can take until it answers its health. Drukbox waits a minute for the
# service, and its secrets proxy learns a new app server in seconds.
_START_SECONDS = 90
# How long the app server of before can finish the requests that it has, before core deletes it.
_FINISH_SECONDS = 30

_bearer_scheme = HTTPBearer(auto_error=False, scheme_name="appsInstall")

router = APIRouter(prefix="/api/app-server", tags=["apps"])

# The one client of the process. Each class of an app of the app server holds it, and an install
# sends it to the new app server, so a run that goes on calls the new app server at its next try.
_client: AppServerClient | None = None
# What the app server of now declared in web, which the next install removes: the manifest, the
# apps, the workflows, the instructions and the webhooks of the files, and the routes.
_declared: dict | None = None


def is_starting() -> bool:
    """Whether this installation has an app server that web is not connected to yet. In that
    time web knows no run and no route of an app of the app server."""
    return bool(get_settings().app_server_image) and not _declared


async def wait_until_connected() -> None:
    """Return when web knows the apps of the app server. It is no checkpoint, so a workflow can call
    it, and a replay waits only when web is not connected then."""
    while is_starting():
        await asyncio.sleep(0.5)


def read_files(folder: Path) -> dict[str, str]:
    """The text of each manifest file of ``folder``, by its name."""
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(folder.glob("*.yaml"))
        if path.is_file() and not path.is_symlink()
    }


def get_file_digests(files: dict[str, str]) -> dict[str, str]:
    """The digest of the text of each of ``files``, by its name."""
    return {name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}


def read_app_server(settings: Settings) -> dict | None:
    """Which app server the last install left: its id, its address, its host at Drukbox, its image,
    its release, and the digest of each file that it got. None before the first install. What
    the app server declares is only in the app server, and web asks it."""
    path = settings.data_dir / constants.APP_SERVER_FILE
    if path.is_file():
        return json.loads(path.read_text())


def list_changed_files() -> list[str]:
    """The name of each manifest file that the folder holds with another text than the app server
    of now got: a changed file, a new file, and a file that is gone. The next install puts
    all of them in use."""
    settings = get_settings()
    app_server = read_app_server(settings)
    installed = app_server["files"] if app_server else {}
    held = get_file_digests(read_files(settings.manifests_dir))
    return sorted(
        name for name in installed.keys() | held.keys() if installed.get(name) != held.get(name)
    )


def _save_app_server(settings: Settings, app_server: dict) -> None:
    path = settings.data_dir / constants.APP_SERVER_FILE
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(app_server))
    # A start of web never reads a half of the file.
    draft.replace(path)


def _make_client(settings: Settings, app_server: dict) -> AppServerClient:
    secret = secrets.get_app_server_secret(settings, app_server["app_server_id"]).encode()
    return AppServerClient(app_server["url"], release=app_server["release"], secret=secret)


def read_manifest(settings: Settings, app_server: dict) -> dict:
    """What ``app_server`` declares, for the start of web, where no event loop serves yet. Raise
    ``AppServerDownError`` when the app server gives no manifest in a few seconds."""
    path = "/_druks/manifest"
    secret = secrets.get_app_server_secret(settings, app_server["app_server_id"]).encode()
    headers = {
        signature.PROTOCOL_HEADER: signature.PROTOCOL,
        signature.SIGNATURE_HEADER: signature.sign(secret, "GET", path, b""),
    }
    try:
        answer = httpx.get(f"{app_server['url']}{path}", headers=headers, timeout=3)
    except httpx.TransportError as error:
        raise AppServerDownError(f"{type(error).__name__} {error}".strip()) from error
    signed = answer.headers.get(signature.SIGNATURE_HEADER, "")
    if answer.status_code == 200 and signature.is_signed(
        signed, secret, "GET", path, answer.content
    ):
        return answer.json()
    raise AppServerDownError(f"HTTP {answer.status_code} with no signature of the app server")


def declare_running_apps(settings: Settings) -> None:
    """Declare the apps of the app server that runs in a command of ``druks``, which serves no
    route. Nothing before the first install. Raise ``AppServerDownError`` as ``read_manifest``
    does."""
    if app_server := read_app_server(settings):
        declare_apps(_make_client(settings, app_server), read_manifest(settings, app_server))


def connect_running_app_server(
    api: FastAPI, settings: Settings, app_server: dict, manifest: dict
) -> None:
    """Declare the apps of ``manifest``, which the running ``app_server`` gave, while web starts:
    before it builds its tools, and before DBOS recovers the runs."""
    global _client, _declared
    _client = _make_client(settings, app_server)
    record = packages.read_record(settings.data_dir)
    _declared = _declare(
        api,
        manifest,
        packages.list_folders(settings.data_dir, record),
        packages.read_changes(settings.data_dir, record),
    )


def _declare(
    api: FastAPI,
    manifest: dict,
    package_folders: list[Path],
    package_changes: Mapping[str, datetime],
) -> dict:
    """Declare the apps of ``manifest`` in web, with the frontends of ``package_folders`` and
    the times of ``package_changes``, and return each thing that this adds."""
    workflows_before = registry.workflow_registry.all()
    instructions_before = registry.instruction_registry.all()
    webhooks_before = registry.webhook_registry.all()
    routes = list(api.router.routes)
    connect_app_server(api, _client, manifest, package_folders, package_changes)
    added = [route for route in api.router.routes if all(route is not old for old in routes)]
    # A route that comes after the one for each unknown path never answers.
    where = next(
        (
            index
            for index, route in enumerate(routes)
            if getattr(route, "path", "") == constants.UNKNOWN_API_PATH
        ),
        len(routes),
    )
    api.router.routes[:] = [*routes[:where], *added, *routes[where:]]
    return {
        "manifest": manifest,
        "apps": [
            registry.get_app(app["name"]) for app in manifest["apps"] if app["status"] == "loaded"
        ],
        "workflows": [
            workflow
            for workflow in registry.workflow_registry.all()
            if all(workflow is not old for old in workflows_before)
        ],
        "instructions": [
            instruction
            for instruction in registry.instruction_registry.all()
            if all(instruction is not old for old in instructions_before)
        ],
        "webhooks": [
            webhook
            for webhook in registry.webhook_registry.all()
            if all(webhook is not old for old in webhooks_before)
        ],
        "routes": added,
    }


def _remove_declared(api: FastAPI) -> None:
    """Remove from web each thing that the app server of now declared there."""
    global _declared
    disconnect_events()
    declared = _declared or {"apps": [], "workflows": [], "instructions": [], "webhooks": []}
    scheduled = list(declared["workflows"])
    for app in declared["apps"]:
        scheduled += app.workflows.all()
        registry.app_registry.remove(app)
        registry.forget_app(app)
        # The package of an app of the app server is only a name.
        del sys.modules[app.package]
    for workflow in declared["workflows"]:
        registry.workflow_registry.remove(workflow)
    for instruction in declared["instructions"]:
        registry.instruction_registry.remove(instruction)
    for webhook in declared["webhooks"]:
        registry.webhook_registry.remove(webhook)
    for workflow in scheduled:
        durable_engine.remove_schedule(workflow.kind)
    api.router.routes[:] = [
        route
        for route in api.router.routes
        if all(route is not old for old in declared.get("routes", []))
    ]
    _declared = None


def declare_watchers(manifests: dict[Path, spec.Manifest]) -> None:
    """Make the workflow of each Watcher file of ``manifests`` again, as the check of the
    folder read them. A watcher runs only when something takes its event, so this comes after
    the apps of the app server are declared."""
    for workflow in registry.workflow_registry.all():
        if getattr(workflow, "watcher", None):
            registry.workflow_registry.remove(workflow)
            durable_engine.remove_schedule(workflow.kind)
    for file in manifests.values():
        if file.kind == "Watcher":
            manifest_loader.declare_watcher(file)


def set_workflow_files(manifests: dict[Path, spec.Manifest]) -> None:
    """Give the class of each workflow of the app server its Workflow file of ``manifests``, as the
    check of the folder read it. The Workflows page lists a workflow by its file."""
    for file in manifests.values():
        workflow = registry.get_workflow(file.name) if file.kind == "Workflow" else None
        # The app server did not load the file of an app that failed there.
        if workflow and workflow._app_server_file:
            workflow.manifest = file


def switch_to_app_server(
    api: FastAPI,
    app_server: dict,
    manifest: dict,
    manifests: dict[Path, spec.Manifest],
    package_folders: list[Path],
    package_changes: Mapping[str, datetime],
) -> None:
    """Let the running web use ``app_server``, which answered ``manifest`` to the files of
    ``manifests``, with the frontends of ``package_folders`` and the times of
    ``package_changes``. ``_refresh_web`` then updates the tools, the schedules and the runs.

    Nothing awaits here, so no request sees a half of the change. A failure leaves web on
    the app server of before."""
    global _client, _declared
    client = _make_client(get_settings(), app_server)
    state = _read_state(api)
    if _client:
        _client.switch_to(client.url, release=client.release, secret=client.secret)
    else:
        _client = client
    try:
        _remove_declared(api)
        _declared = _declare(api, manifest, package_folders, package_changes)
        set_workflow_files(manifests)
        # The services of the files take the place of the ones that web holds, and a service
        # whose file is gone goes too.
        for service in registry.service_registry.declared():
            if service.__module__.startswith("druks_manifest_"):
                registry.service_registry.remove(service)
        for file in manifests.values():
            if file.kind == "Service":
                manifest_loader.declare_service(file)
        declare_watchers(manifests)
        workflows.register_workflows()
        # Two tools with one name, or a tool with no text, refuse the files here, where
        # web can still go back.
        check_agent_tools(api)
    except BaseException:
        _restore_state(api, state)
        raise


def _read_state(api: FastAPI) -> dict:
    """What a switch changes in web, as it is now."""
    return {
        "app_server": _client and (_client.url, _client.release, _client.secret),
        "declared": _declared,
        "registries": [
            (each, items)
            for each, items in (
                (registry.app_registry, registry.app_registry.all()),
                (registry.workflow_registry, registry.workflow_registry.all()),
                (registry.instruction_registry, registry.instruction_registry.all()),
                (registry.webhook_registry, registry.webhook_registry.all()),
                (registry.service_registry, registry.service_registry.declared()),
            )
        ],
        "routes": list(api.router.routes),
        "modules": {
            name: module
            for name, module in sys.modules.items()
            if name.startswith("druks_app_server_")
        },
        "openapi": getattr(api.state, "app_server_openapi", ({}, {})),
    }


def _restore_state(api: FastAPI, state: dict) -> None:
    """Make web as ``_read_state`` found it, after a switch that failed."""
    global _client, _declared
    # The address first: each later line can fail, and web must not call the new app server.
    if state["app_server"]:
        url, release, secret = state["app_server"]
        _client.switch_to(url, release=release, secret=secret)
    else:
        _client = None
        watchers.configure_app_server(None)
    # Also what web declared of the new manifest before the failure.
    disconnect_events()
    apps = state["registries"][0][1]
    for app in registry.app_registry.all():
        if all(app is not old for old in apps):
            registry.forget_app(app)
    for each, items in state["registries"]:
        each.clear()
        for item in items:
            each.register(item)
    for app in apps:
        registry.register_app(app)
    for name in [name for name in sys.modules if name.startswith("druks_app_server_")]:
        del sys.modules[name]
    sys.modules.update(state["modules"])
    api.router.routes[:] = state["routes"]
    api.state.app_server_openapi = state["openapi"]
    api.openapi_schema = None
    _declared = state["declared"]
    if _declared:
        connect_events(_declared["manifest"])
        # The schedule of a workflow of the app server of before, and what web knows of its tools.
        workflows.register_workflows()
        check_agent_tools(api)


async def _refresh_web(api: FastAPI) -> int:
    """Update what web builds from the apps that are in place: the tools for agents, the
    schedules, the live runs of changed files, and the timers. Return how many runs this
    cancelled. A failure here leaves the rest for the next install, which does all of it."""
    for value in vars(fastapi_models).values():
        # FastAPI keeps each route function that it saw, also of a class that is gone.
        if hasattr(value, "cache_clear"):
            value.cache_clear()
    # The OpenAPI document of every route takes most of a second.
    await asyncio.to_thread(refresh_tools, api)
    async with durable_engine.step_session() as session:
        await durable_engine.apply_schedules(session)
    cancelled = 0
    async with durable_engine.step_session() as session:
        for run in await Run.list_changed(session):
            await run.cancel(failure=FILE_CHANGED_FAILURE)
            cancelled += 1
    for app in _declared["apps"]:
        try:
            await app.on_startup()
        except Exception:
            logger.exception("app %r on_startup failed after an install", app.name)
    await _tell_app_changes()
    return cancelled


async def _tell_app_changes() -> None:
    """Queue the line that the app changed for each open question of the code of before. Web
    also does this when it starts, so a crash after a switch loses none. Log a failure: the
    first answer to a question then tells the person."""
    kinds = [
        workflow.kind
        for app in _declared["apps"]
        if app._app_server_changed_at
        for workflow in app.workflows.all()
    ]
    try:
        async with durable_engine.step_session() as session:
            for run in await Run.list_waiting(session, kinds):
                if "app_changed_at" in await run.get_ask():
                    await run.queue_app_change()
    except Exception:
        logger.exception("Druks did not queue the messages that say that an app changed.")


async def _list_waiting_runs(old_apps: list[type[App]]) -> list[dict]:
    """The runs that wait for an answer of each app whose code this install changed or
    removed. ``old_apps`` are the apps of the app server of before."""
    changed_at = {app.name: app._app_server_changed_at for app in _declared["apps"]}
    changed_apps = [
        app for app in old_apps if changed_at.get(app.name, "removed") != app._app_server_changed_at
    ]
    kinds = [workflow.kind for app in changed_apps for workflow in app.workflows.all()]
    async with durable_engine.step_session() as session:
        return [
            {
                "run": run.id,
                "workflow": run.kind,
                "question": (await run.get_ask()).get("label", ""),
                "note": constants.RUN_GOES_ON if run.workflow else constants.RUN_CANNOT_GO_ON,
            }
            for run in await Run.list_waiting(session, kinds)
        ]


async def _wait_until_ready(client: AppServerClient) -> None:
    """Wait for the signed health of a new app server. The first calls can fail while the app server
    starts, and while the secrets proxy of Drukbox learns the app server."""
    deadline = time.monotonic() + _START_SECONDS
    while True:
        try:
            await client.get_health()
        except (AppServerDownError, FatalError) as error:
            if time.monotonic() > deadline:
                raise InstallError(
                    f"The new app server did not answer in {_START_SECONDS} seconds: {error}. "
                    "Read the log of Drukbox, which has the end of the log of the app server. Then "
                    "run `druks apps install` again."
                ) from error
            await asyncio.sleep(0.5)
        else:
            return


async def _check_folder(settings: Settings, record: dict) -> dict[Path, spec.Manifest]:
    """The files of the manifests folder, with the services of core and the packages of
    ``record``. It raises each refusal of each file."""
    return await asyncio.to_thread(
        check_manifests,
        [],
        settings.manifests_dir,
        package_folders=packages.list_folders(settings.data_dir, record),
    )


async def _install_packages(
    client: AppServerClient,
    settings: Settings,
    record: dict,
    source: bytes,
    repository: str,
    commit: str,
) -> dict:
    """Let the new app server of ``client`` install the packages of ``record``, and build
    ``source``, the ``commit`` of ``repository``. Return the new record."""
    image = settings.app_server_image
    wheels = packages.read_wheels(settings.data_dir, record, image)
    packages.check_size([source, *wheels.values()])
    try:
        built, installed = await client.put_packages(
            source, wheels, is_resolved=packages.is_resolved(record, image)
        )
    except (AppServerDownError, FatalError) as error:
        raise InstallError(str(error)) from error
    added = {"repository": repository, "commit": commit, "wheel": built} if built else None
    return packages.save_wheels(settings.data_dir, record, installed, added, image)


async def _change_tables(
    client: AppServerClient,
    manifests: dict[Path, spec.Manifest],
    app_names: set[str],
    switch: Callable[[], None],
    *,
    is_confirmed: bool,
) -> dict:
    """Run the changes of the tables that the new app server of ``client`` lists for the App files
    of ``manifests`` and the migrations of the Python apps, in one transaction of the apps
    database. Return their SQL and the backups of the tables that core made first. A finding
    of Squawk refuses the changes, unless the operator confirmed them. ``app_names`` holds
    each app of the installation, also one that is turned off.

    ``switch`` moves web to the new app server before the commit. When it fails, no table changes,
    so the app server of before still fits them.

    The app server of before serves while core adds a table or a column that takes an empty value.
    For each other change, the requests to it wait until web uses the new app server."""
    async with durable_engine.step_session() as session:
        core_revisions = await app_tables.read_core_revisions(await session.connection())
    listed = await client.list_table_changes(core_revisions)
    if listed["refusals"]:
        raise InstallError("\n".join(listed["refusals"]))
    for line in listed["kept"]:
        logger.info(line)
    changes = listed["changes"]
    migrations = listed["migrations"]
    backups = []
    tables_engine = create_async_engine(get_tables_url(get_settings()), poolclass=NullPool)
    try:
        # The names of the apps come from the check of core, and not from the app server.
        app_tables.check_changes(
            changes,
            [file.name for file in manifests.values() if file.kind == "App"],
            app_names,
        )
        moved_apps = set()
        if migrations:
            async with tables_engine.connect() as apps:
                moved_apps = await app_tables.list_moved_apps(apps, core_revisions)
        # Core keeps the rows that an app brings from there, so no change of a move loses one.
        examined = [
            {
                "kind": "migration",
                "sql": migration["changes"],
            }
            for migration in migrations
            if migration["app"] not in moved_apps
        ]
        findings = "\n".join(await app_tables.examine_changes([*changes, *examined]))
        if findings and not is_confirmed:
            raise InstallError(
                f"Squawk found a risk in the changes of the tables:\n{findings}\n"
                "Druks changed no table. To run these changes, run "
                "`druks apps install --confirm`."
            )
        if findings:
            logger.warning("The operator confirmed these findings of Squawk:\n%s", findings)
        if _client and (
            any(change["kind"] not in constants.SAFE_KINDS for change in changes)
            # Core does not know what a migration does.
            or any(migration["changes"] for migration in migrations)
        ):
            _client.hold_requests()
        if changes or migrations:
            async with durable_engine.step_session() as session, tables_engine.begin() as apps:
                core = await session.connection()
                backups = await app_tables.apply_changes(core, apps, changes, app_names)
                keys = secrets.get_encryption_keys(get_settings())
                backups += await app_tables.apply_migrations(
                    core,
                    apps,
                    migrations,
                    keys,
                    moved_apps,
                    # The app server can leave out the name of an app that has tables in core.
                    app_names | core_revisions.keys(),
                )
                switch()
        else:
            switch()
    except TableChangeError as error:
        raise InstallError(str(error)) from error
    except OperationalError as error:
        raise InstallError(
            "Druks cannot open the apps database with the login of the tables: "
            f"{' '.join(str(error.orig).split())} Run the installer again. It makes the login, "
            "or its log gives the SQL that an administrator must run."
        ) from error
    finally:
        await tables_engine.dispose()
    return {
        "table_changes": [
            *(statement for change in changes for statement in change["sql"]),
            *(
                statement
                for migration in migrations
                for statement in [*migration["new"], *migration["changes"]]
            ),
        ],
        "table_backups": backups,
    }


async def install(
    api: FastAPI,
    *,
    is_strict: bool = True,
    can_keep_failed_apps: bool = False,
    has_lock: bool = False,
    is_confirmed: bool = False,
    repository: str = "",
    commit: str = "",
    token: str = "",
    removed_package: str = "",
) -> dict:
    """Install the manifests folder as it is: check it, start a new app server with its files,
    change the tables, and let web use the new app server. Return what the install did.

    A refusal raises ``ManifestError`` or ``InstallError``, and the app server of before serves. An
    app that does not load in the new app server refuses the install. An install that is not
    ``is_strict`` takes the other apps: the start of web does this, so that one app does not
    stop each of them. An install that ``can_keep_failed_apps`` takes an app that failed in
    the app server of before too: a save of the Workflows page does this, because the page changes
    no App file. That save writes its file first, so it ``has_lock``: it holds the lock of
    the installs from before the write, and no other install takes the file in between. Only
    an install that ``is_confirmed`` runs a change of a table in which Squawk found a risk.

    ``commit`` of ``repository`` is a Python package that the install adds, or a new version
    of one, and ``token`` opens a private repository. ``removed_package`` is the name of one
    that goes away. Each other package stays."""
    settings = get_settings()
    if not settings.app_server_image:
        raise InstallError(
            "This installation has no app server, so its apps run in web and change at a "
            "restart. Set DRUKS_APP_SERVER_IMAGE to the image of Druks, and start Druks again."
        )
    started_at = time.monotonic()
    async with contextlib.nullcontext() if has_lock else lock(constants.INSTALL_LOCK):
        folder = settings.manifests_dir
        old_record = record = packages.read_record(settings.data_dir)
        source = b""
        if removed_package:
            folders = packages.list_folders(settings.data_dir, record)
            record = packages.remove_package(record, removed_package)
            kept = packages.list_folders(settings.data_dir, record)
            named = (packages.list_apps(folders) - packages.list_apps(kept)) & set(settings.apps)
            if named:
                raise InstallError(
                    f"druks.toml names the app {min(named)} of the package {removed_package}. "
                    f"Remove [apps.{min(named)}] and start web again, then remove the package."
                )
        if repository:
            source = await packages.fetch_source(repository, commit, token)
            record = packages.drop_repository(record, repository)
        if not repository:
            # A refusal of a file then needs no app server.
            manifests = await _check_folder(settings, record)
            files = read_files(folder)
        new_app_server = {"app_server_id": uuid7().hex, "release": packages.get_release([])}
        new_app_server |= await hosts.start_app_server(
            settings, new_app_server["app_server_id"], new_app_server["release"]
        )
        try:
            client = _make_client(settings, new_app_server)
            await _wait_until_ready(client)
            if source or record["packages"]:
                record = await _install_packages(
                    client, settings, record, source, repository, commit
                )
                new_app_server["release"] = packages.get_release(record["wheels"])
                client = _make_client(settings, new_app_server)
            if repository:
                manifests = await _check_folder(settings, record)
                files = read_files(folder)
            try:
                manifest = await client.put_files(files, sorted(list_disabled_apps()))
            except FatalError as error:
                raise InstallError(str(error)) from error
            failed_apps = {
                app["name"]: app["error"] for app in manifest["apps"] if app["status"] == "failed"
            }
            kept_apps = set()
            if can_keep_failed_apps and _declared:
                kept_apps = {
                    app["name"]
                    for app in _declared["manifest"]["apps"]
                    if app["status"] == "failed"
                }
            if failed_apps.keys() - kept_apps and is_strict:
                raise InstallError(
                    "\n".join(
                        f"The app {name} does not load in the app server: {error}. Fix the app, "
                        f"then run `druks apps install` again. Or set `enabled = false` under "
                        f"`[apps.{name}]` in druks.toml, then start web again."
                        for name, error in failed_apps.items()
                        if name not in kept_apps
                    )
                )
            old_app_server = read_app_server(settings)
            folders = packages.list_folders(settings.data_dir, record)

            def switch() -> None:
                packages.mark_changes(record, old_record)
                changes = packages.read_changes(settings.data_dir, record)
                switch_to_app_server(api, new_app_server, manifest, manifests, folders, changes)

            await hosts.keep_app_server(settings, new_app_server)
            state = _read_state(api)
            app_names = {file.name for file in manifests.values() if file.kind == "App"}
            app_names |= {app["name"] for app in manifest["apps"]} | set(settings.apps)
            try:
                tables = await _change_tables(
                    client, manifests, app_names, switch, is_confirmed=is_confirmed
                )
            except BaseException:
                if _declared is not state["declared"]:
                    # The commit failed after the switch.
                    _restore_state(api, state)
                raise
            # The requests that waited for a change of the tables go to the app server of now.
            _client.release_requests()
        except BaseException:
            if _client:
                _client.release_requests()
            await hosts.stop_app_server(settings, new_app_server)
            raise
        # web uses the new app server from here on, so a later failure is no failure of the install.
        packages.save_record(settings.data_dir, record)
        _save_app_server(
            settings,
            new_app_server | {"image": settings.app_server_image, "files": get_file_digests(files)},
        )
        cancelled, waiting_runs = 0, []
        try:
            cancelled = await _refresh_web(api)
            old_apps = state["declared"]["apps"] if state["declared"] else []
            waiting_runs = await _list_waiting_runs(old_apps)
        except Exception:
            logger.exception(
                "web uses the new app server, but did not update all of its tools, schedules, "
                "runs and timers. Fix the cause below, then run `druks apps install` again."
            )
        finally:
            if old_app_server:
                await _stop_old_app_server(settings, old_app_server)
    return {
        "apps": [app.name for app in _declared["apps"]],
        "failed_apps": failed_apps,
        "workflows": [workflow["kind"] for workflow in manifest["workflows"]],
        "packages": [
            {key: package[key] for key in ("name", "repository", "commit")}
            for package in record["packages"]
        ],
        **tables,
        "cancelled_runs": cancelled,
        "waiting_runs": waiting_runs,
        "seconds": round(time.monotonic() - started_at, 1),
    }


async def _stop_old_app_server(settings: Settings, app_server: dict) -> None:
    """Delete ``app_server``, which web used before, when its requests ended. Log a failure."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(_FINISH_SECONDS):
            while _client.requests_in_flight.get(app_server["url"]):
                await asyncio.sleep(0.1)
    try:
        await hosts.stop_app_server(settings, app_server)
    except Exception:
        logger.exception(
            "Druks did not delete the host %s of the app server of before. Delete it in Drukbox.",
            app_server["host_id"],
        )


async def ensure_app_server(api: FastAPI) -> None:
    """After the start of web, make sure that web uses an app server that serves the files of the
    folder in this release.

    Keep the app server of the last install when it does. Start a new app server when that one
    is gone, when it refuses the signature of a new secrets key, and when a file of the folder,
    the apps that druks.toml turns off or the image of Druks changed while web was down. Log a
    failure: the apps of the app server then do not run."""
    settings = get_settings()
    app_server = read_app_server(settings)
    reason = "there is no app server yet"
    if app_server:
        try:
            client = _make_client(settings, app_server)
            health = await client.get_health()
        except (AppServerDownError, FatalError) as error:
            reason = f"the app server does not answer: {error}"
        else:
            files = read_files(settings.manifests_dir)
            if health["files"] != packages.get_digest(files, sorted(list_disabled_apps())):
                reason = "the files of the folder or the apps that are turned off changed"
            # Each image of the channel ``main`` has the version of the last release.
            elif app_server.get("image") != settings.app_server_image:
                reason = "the image of Druks changed"
            elif app_server["release"] != packages.get_release(
                packages.read_record(settings.data_dir)["wheels"]
            ):
                reason = "Druks has another version, or the app server has other packages"
            elif _declared:
                await _tell_app_changes()
                return
            else:
                reason = ""
    try:
        if reason:
            logger.info("Druks starts a new app server, because %s.", reason)
            logger.info("The app server runs: %s", await install(api, is_strict=False))
        else:
            # The start of web did not reach the app server, which runs.
            record = packages.read_record(settings.data_dir)
            manifests = await _check_folder(settings, record)
            folders = packages.list_folders(settings.data_dir, record)
            changes = packages.read_changes(settings.data_dir, record)
            switch_to_app_server(
                api, app_server, await client.get_manifest(), manifests, folders, changes
            )
            await _refresh_web(api)
    except Exception:
        logger.exception(
            "Druks could not connect an app server, so the apps of the app server do not run. Fix "
            "the cause below, then run `druks apps install`."
        )


@router.post("/install", include_in_schema=False)
async def post_install(
    request: Request,
    confirm: bool = Body(False),
    repository: str = Body(""),
    commit: str = Body(""),
    token: str = Body(""),
    remove: str = Body(""),
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict:
    """Run an install for ``druks apps install``, and answer what it did. The bearer of the
    command is the only credential here. A refusal of the install is a 422 with its reason."""
    given = bearer.credentials if bearer else ""
    expected = secrets.get_install_token(get_settings())
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=403)
    try:
        return await install(
            request.app,
            is_confirmed=confirm,
            repository=repository,
            commit=commit,
            token=token,
            removed_package=remove,
        )
    except (ManifestError, InstallError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
