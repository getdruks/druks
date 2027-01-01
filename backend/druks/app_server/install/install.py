"""The install of the manifests folder with no restart. Core starts a new app server and gives
it the files. Then core changes the tables, and the running web uses the new app server.
``druks apps install`` calls the route of this module."""

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import time
from pathlib import Path

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from fastapi.dependencies import models as fastapi_models
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from uuid_utils.compat import uuid7

from druks.app_server import constants
from druks.app_server.client import AppServerClient
from druks.app_server.exceptions import AppServerDownError, InstallError
from druks.apps import App
from druks.durable import engine as durable_engine
from druks.durable.constants import FILE_CHANGED_FAILURE
from druks.durable.exceptions import FatalError
from druks.durable.models import Run
from druks.locks import lock
from druks.manifests import spec
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.mcp.server import refresh_tools
from druks.settings import Settings, get_settings, list_disabled_apps

from . import connection, hosts, packages, secrets
from .connection import connected_app_server
from .packages import PackageRecord
from .table_plan import change_tables

logger = logging.getLogger(__name__)

# How long a new app server can take until it answers its health. Drukbox waits a minute for the
# service, and its secrets proxy learns a new app server in seconds.
_START_SECONDS = 90
# How long the app server of before can finish the requests that it has, before core deletes it.
_FINISH_SECONDS = 30

_bearer_scheme = HTTPBearer(auto_error=False, scheme_name="appsInstall")

router = APIRouter(prefix="/api/app-server", tags=["apps"])


def read_file_texts(folder: Path) -> dict[str, str]:
    """The text of each manifest file of ``folder``, by its name."""
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(folder.glob("*.yaml"))
        if path.is_file() and not path.is_symlink()
    }


def get_file_digests(file_texts: dict[str, str]) -> dict[str, str]:
    """The digest of the text of each of ``file_texts``, by its name."""
    return {name: hashlib.sha256(text.encode()).hexdigest() for name, text in file_texts.items()}


def list_changed_files() -> list[str]:
    """The name of each manifest file that the folder holds with another text than the app server
    of now got: a changed file, a new file, and a file that is gone. The next install puts
    all of them in use."""
    settings = get_settings()
    app_server = connection.read_app_server(settings)
    installed = app_server["files"] if app_server else {}
    held = get_file_digests(read_file_texts(settings.manifests_dir))
    return sorted(
        name for name in installed.keys() | held.keys() if installed.get(name) != held.get(name)
    )


def _save_app_server(settings: Settings, app_server: dict) -> None:
    path = settings.data_dir / constants.APP_SERVER_FILE
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(app_server))
    # A start of web never reads a half of the file.
    draft.replace(path)


async def _update_web_after_switch(api: FastAPI) -> int:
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
    for app in connected_app_server.declaration.apps:
        try:
            await app.on_startup()
        except Exception:
            logger.exception("app %r on_startup failed after an install", app.name)
    await _queue_app_change_messages()
    return cancelled


async def _queue_app_change_messages() -> None:
    """Queue the line that the app changed for each open question of the code of before. Web
    also does this when it starts, so a crash after a switch loses none. Log a failure: the
    first answer to a question then tells the person."""
    kinds = [
        workflow.kind
        for app in connected_app_server.declaration.apps
        if app._code_changed_at
        for workflow in app.workflows.all()
    ]
    try:
        async with durable_engine.step_session() as session:
            for run in await Run.list_waiting(session, kinds):
                if "app_changed_at" in await run.get_ask():
                    await run.queue_app_change()
    except Exception:
        logger.exception("Druks did not queue the messages that say that an app changed.")


async def _list_waiting_runs_of_changed_apps(old_apps: list[type[App]]) -> list[dict]:
    """The runs that wait for an answer of each app whose code this install changed or
    removed. ``old_apps`` are the apps of the app server of before."""
    changed_at = {app.name: app._code_changed_at for app in connected_app_server.declaration.apps}
    changed_apps = [
        app for app in old_apps if changed_at.get(app.name, "removed") != app._code_changed_at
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


async def _choose_packages(
    settings: Settings,
    package_record: PackageRecord,
    *,
    repository: str,
    commit: str,
    token: str,
    removed_package: str,
) -> tuple[PackageRecord, bytes]:
    """``package_record`` without the package that goes away or that ``repository`` replaces, and
    the source of ``commit`` of ``repository``, which is empty with no repository."""
    source = b""
    if removed_package:
        folders = package_record.list_folders()
        package_record = package_record.without_package(removed_package)
        kept = package_record.list_folders()
        named = (packages.list_python_apps(folders) - packages.list_python_apps(kept)) & set(
            settings.apps
        )
        if named:
            raise InstallError(
                f"druks.toml names the app {min(named)} of the package {removed_package}. "
                f"Remove [apps.{min(named)}] and start web again, then remove the package."
            )
    if repository:
        source = await packages.fetch_source(repository, commit, token)
        package_record = package_record.without_repository(repository)
    return package_record, source


async def _wait_until_app_server_answers(client: AppServerClient) -> None:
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


async def _check_manifest_files(
    settings: Settings, package_record: PackageRecord
) -> dict[Path, spec.Manifest]:
    """The files of the manifests folder, with the services of core and the packages of
    ``package_record``. It raises each refusal of each file."""
    return await asyncio.to_thread(
        check_manifests,
        [],
        settings.manifests_dir,
        package_folders=package_record.list_folders(),
    )


async def _install_packages(
    client: AppServerClient,
    settings: Settings,
    package_record: PackageRecord,
    source: bytes,
    repository: str,
    commit: str,
) -> PackageRecord:
    """Let the new app server of ``client`` install the packages of ``package_record``, and build
    ``source``, the ``commit`` of ``repository``. Return the new record."""
    image = settings.app_server_image
    wheels = package_record.read_wheels(image)
    packages.check_packages_size([source, *wheels.values()])
    try:
        built_wheel, installed_wheels = await client.put_packages(
            source, wheels, is_resolved=package_record.is_resolved(image)
        )
    except (AppServerDownError, FatalError) as error:
        raise InstallError(str(error)) from error
    built_package = (
        {"repository": repository, "commit": commit, "wheel": built_wheel} if built_wheel else None
    )
    return package_record.save_wheels(installed_wheels, built_package, image)


def _get_failed_apps(manifest: dict) -> dict[str, str]:
    """The error of each app of ``manifest`` that did not load, by the name of the app."""
    return {app["name"]: app["error"] for app in manifest["apps"] if app["status"] == "failed"}


async def _load_manifest_files(
    client: AppServerClient,
    file_texts: dict[str, str],
    *,
    needs_all_apps: bool,
    can_keep_failed_apps: bool,
) -> dict:
    """Let the new app server of ``client`` load ``file_texts``, and return its manifest. Refuse an
    app that does not load, as ``install_with_lock_held`` says."""
    try:
        manifest = await client.put_files(file_texts, sorted(list_disabled_apps()))
    except FatalError as error:
        raise InstallError(str(error)) from error
    kept_apps = {}
    if can_keep_failed_apps and connected_app_server.declaration.manifest:
        kept_apps = _get_failed_apps(connected_app_server.declaration.manifest)
    refusals = [
        f"The app {name} does not load in the app server: {error}. Fix the app, "
        f"then run `druks apps install` again. Or set `enabled = false` under "
        f"`[apps.{name}]` in druks.toml, then start web again."
        for name, error in _get_failed_apps(manifest).items()
        if name not in kept_apps
    ]
    if refusals and needs_all_apps:
        raise InstallError("\n".join(refusals))
    return manifest


async def _move_web(
    api: FastAPI,
    app_server: dict,
    manifest: dict,
    checked_files: dict[Path, spec.Manifest],
    package_record: PackageRecord,
    old_package_record: PackageRecord,
    *,
    is_risk_confirmed: bool,
) -> dict:
    """Change the tables, and move web to ``app_server`` before the commit. Return what
    ``change_tables`` gives. A failure leaves the tables and web as they were."""
    settings = get_settings()
    all_app_names = {file.name for file in checked_files.values() if file.kind == "App"}
    all_app_names |= {app["name"] for app in manifest["apps"]} | set(settings.apps)
    web_before = None
    try:
        async with change_tables(
            connection.make_client(settings, app_server),
            checked_files,
            all_app_names,
            is_risk_confirmed=is_risk_confirmed,
        ) as tables:
            package_record.set_code_change_times(old_package_record)
            web_before = connection.switch_to_app_server(
                api, app_server, manifest, checked_files, package_record
            )
    except BaseException:
        if web_before:
            # The commit failed after the switch.
            connected_app_server.restore_state(api, web_before)
        raise
    finally:
        # The requests that waited for a change of the tables go to the app server of now.
        if connected_app_server.client:
            connected_app_server.client.resume_requests()
    return tables


async def _finish_move(
    api: FastAPI, settings: Settings, old_app_server: dict | None, old_apps: list[type[App]]
) -> dict:
    """Update web, which uses the new app server, and delete ``old_app_server``. Return how many
    runs this cancelled, and the runs of ``old_apps`` that wait for an answer. Log a failure: the
    install is done."""
    cancelled, waiting_runs = 0, []
    try:
        cancelled = await _update_web_after_switch(api)
        waiting_runs = await _list_waiting_runs_of_changed_apps(old_apps)
    except Exception:
        logger.exception(
            "web uses the new app server, but did not update all of its tools, schedules, "
            "runs and timers. Fix the cause below, then run `druks apps install` again."
        )
    finally:
        if old_app_server:
            await _stop_old_app_server(settings, old_app_server)
    return {"cancelled_runs": cancelled, "waiting_runs": waiting_runs}


async def install(
    api: FastAPI,
    *,
    needs_all_apps: bool = True,
    is_risk_confirmed: bool = False,
    repository: str = "",
    commit: str = "",
    token: str = "",
    removed_package: str = "",
) -> dict:
    """Wait for the lock of the installs, and do ``install_with_lock_held``. Return what it did,
    and how long it took."""
    if not get_settings().app_server_image:
        raise InstallError(
            "This installation has no app server, so its apps run in web and change at a "
            "restart. Set DRUKS_APP_SERVER_IMAGE to the image of Druks, and start Druks again."
        )
    started_at = time.monotonic()
    async with lock(constants.INSTALL_LOCK):
        done = await install_with_lock_held(
            api,
            needs_all_apps=needs_all_apps,
            is_risk_confirmed=is_risk_confirmed,
            repository=repository,
            commit=commit,
            token=token,
            removed_package=removed_package,
        )
    return done | {"seconds": round(time.monotonic() - started_at, 1)}


async def install_with_lock_held(
    api: FastAPI,
    *,
    needs_all_apps: bool = True,
    can_keep_failed_apps: bool = False,
    is_risk_confirmed: bool = False,
    repository: str = "",
    commit: str = "",
    token: str = "",
    removed_package: str = "",
) -> dict:
    """Install the manifests folder as it is: check it, start a new app server with its files,
    change the tables, and let web use the new app server. Return what the install did. The
    caller holds ``INSTALL_LOCK``.

    A refusal raises ``ManifestError`` or ``InstallError``, and the app server of before serves. An
    app that does not load in the new app server refuses the install. An install without
    ``needs_all_apps`` takes the other apps: the start of web does this, so that one app does not
    stop each of them. An install that ``can_keep_failed_apps`` takes an app that failed in the app
    server of before too: a save of the Workflows page does this, because the page changes no App
    file. Only an install with ``is_risk_confirmed`` runs a change of a table in which Squawk found
    a risk.

    ``commit`` of ``repository`` is a Python package that the install adds, or a new version
    of one, and ``token`` opens a private repository. ``removed_package`` is the name of one
    that goes away. Each other package stays."""
    settings = get_settings()
    old_package_record = PackageRecord.read(settings.data_dir)
    package_record, source = await _choose_packages(
        settings,
        old_package_record,
        repository=repository,
        commit=commit,
        token=token,
        removed_package=removed_package,
    )
    if not repository:
        # A refusal of a file then needs no app server.
        checked_files = await _check_manifest_files(settings, package_record)
        file_texts = read_file_texts(settings.manifests_dir)
    new_app_server = {"app_server_id": uuid7().hex, "release": packages.get_release_name([])}
    new_app_server |= await hosts.start_app_server(
        settings, new_app_server["app_server_id"], new_app_server["release"]
    )
    try:
        client = connection.make_client(settings, new_app_server)
        await _wait_until_app_server_answers(client)
        if source or package_record.packages:
            package_record = await _install_packages(
                client, settings, package_record, source, repository, commit
            )
            new_app_server["release"] = packages.get_release_name(package_record.wheels)
        if repository:
            checked_files = await _check_manifest_files(settings, package_record)
            file_texts = read_file_texts(settings.manifests_dir)
        manifest = await _load_manifest_files(
            client,
            file_texts,
            needs_all_apps=needs_all_apps,
            can_keep_failed_apps=can_keep_failed_apps,
        )
        old_app_server = connection.read_app_server(settings)
        await hosts.keep_app_server(settings, new_app_server)
        old_apps = connected_app_server.declaration.apps
        tables = await _move_web(
            api,
            new_app_server,
            manifest,
            checked_files,
            package_record,
            old_package_record,
            is_risk_confirmed=is_risk_confirmed,
        )
    except BaseException:
        await hosts.stop_app_server(settings, new_app_server)
        raise
    # web uses the new app server from here on, so a later failure is no failure of the install.
    package_record.save()
    _save_app_server(
        settings,
        new_app_server
        | {"image": settings.app_server_image, "files": get_file_digests(file_texts)},
    )
    runs = await _finish_move(api, settings, old_app_server, old_apps)
    return {
        "apps": [app.name for app in connected_app_server.declaration.apps],
        "failed_apps": _get_failed_apps(manifest),
        "workflows": [workflow["kind"] for workflow in manifest["workflows"]],
        "packages": [
            {key: package[key] for key in ("name", "repository", "commit")}
            for package in package_record.packages
        ],
        **tables,
        **runs,
    }


async def _stop_old_app_server(settings: Settings, old_app_server: dict) -> None:
    """Delete ``old_app_server``, which web used before, when its requests ended. Log a failure."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(_FINISH_SECONDS):
            while connected_app_server.client.requests_in_flight.get(old_app_server["url"]):
                await asyncio.sleep(0.1)
    try:
        await hosts.stop_app_server(settings, old_app_server)
    except Exception:
        logger.exception(
            "Druks did not delete the host %s of the app server of before. Delete it in Drukbox.",
            old_app_server["host_id"],
        )


async def ensure_app_server(api: FastAPI) -> None:
    """After the start of web, make sure that web uses an app server that serves the files of the
    folder in this release.

    Keep the app server of the last install when it does. Start a new app server when that one
    is gone, when it refuses the signature of a new secrets key, and when a file of the folder,
    the apps that druks.toml turns off or the image of Druks changed while web was down. Log a
    failure: the apps of the app server then do not run."""
    settings = get_settings()
    app_server = connection.read_app_server(settings)
    reason = "there is no app server yet"
    if app_server:
        try:
            client = connection.make_client(settings, app_server)
            health = await client.get_health()
        except (AppServerDownError, FatalError) as error:
            reason = f"the app server does not answer: {error}"
        else:
            file_texts = read_file_texts(settings.manifests_dir)
            if health["files"] != packages.get_files_digest(
                file_texts, sorted(list_disabled_apps())
            ):
                reason = "the files of the folder or the apps that are turned off changed"
            # Each image of the channel ``main`` has the version of the last release.
            elif app_server.get("image") != settings.app_server_image:
                reason = "the image of Druks changed"
            elif app_server["release"] != packages.get_release_name(
                PackageRecord.read(settings.data_dir).wheels
            ):
                reason = "Druks has another version, or the app server has other packages"
            elif connected_app_server.declaration.manifest:
                await _queue_app_change_messages()
                return
            else:
                reason = ""
    try:
        if reason:
            logger.info("Druks starts a new app server, because %s.", reason)
            logger.info("The app server runs: %s", await install(api, needs_all_apps=False))
        else:
            # The start of web did not reach the app server, which runs.
            package_record = PackageRecord.read(settings.data_dir)
            checked_files = await _check_manifest_files(settings, package_record)
            connection.switch_to_app_server(
                api, app_server, await client.get_manifest(), checked_files, package_record
            )
            await _update_web_after_switch(api)
    except Exception:
        logger.exception(
            "Druks could not connect an app server, so the apps of the app server do not run. Fix "
            "the cause below, then run `druks apps install`."
        )


@router.post("/install", include_in_schema=False)
async def post_install(
    http_request: Request,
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
            http_request.app,
            is_risk_confirmed=confirm,
            repository=repository,
            commit=commit,
            token=token,
            removed_package=remove,
        )
    except (ManifestError, InstallError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
