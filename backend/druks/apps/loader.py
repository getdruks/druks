import importlib
import importlib.util
import pkgutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING

from druks import models, registry, services
from druks.app_server.install.packages import PackageRecord, list_python_apps
from druks.apps import App
from druks.manifests.check import check_manifests
from druks.settings import get_settings

from . import exceptions
from .installed import resolve_app
from .settings import field_kind

if TYPE_CHECKING:
    from types import ModuleType

    from fastapi import FastAPI

    from druks.manifests.spec import Manifest

_GROUP = "druks.apps"


def load_installed_apps(
    checked: "dict[Path, Manifest] | None" = None,
    *,
    folder: Path | None = None,
    errors: dict[str, Exception] | None = None,
    has_app_server: bool = False,
) -> "dict[Path, Manifest]":
    """Fill the apps registry with every installed app and every App file of ``folder``
    that druks.toml leaves enabled. ``folder`` is ``<data_dir>/manifests/`` unless the
    caller names another one. Check the manifest files of that folder and the watchers of
    the services as one installation. File the workflow and the instructions of each
    Workflow file and the workflow of each watcher in the registries of the installation,
    and register the service of each Service file. ``checked`` holds the files as
    ``check_manifests`` read them, for a caller that ran the check itself. Check that each
    secret file of an app names a Secret setting of it. Register each service of
    ``druks.services`` that druks.toml names. An app that fails to load stops this, unless
    the caller passes ``errors``: then the error goes there under the name of the app, and
    the other apps load. A process calls this once where it starts. With ``has_app_server``,
    web loads only what stays in core: the apps that ship with Druks, the Service files and
    the services. The app server loads the rest. Return the manifest files as the check read
    them."""
    # A model can name a model of another package: Account.teams names Team. The
    # name resolves only when that package is loaded, so a process loads it here.
    import druks.teams.models  # noqa: F401

    # druks.workflows imports this module, and the classes of a file are workflows.
    from druks.manifests import loader as manifest_loader

    settings = get_settings()
    tables = settings.apps
    disabled = {name for name, table in tables.items() if not table.get("enabled", True)}
    registry.app_registry.clear()
    registry.workflow_registry.clear()
    registry.instruction_registry.clear()
    register_enabled_apps(disabled, errors, is_builtin_only=has_app_server)
    register_enabled_services(
        {slug for slug, table in settings.services.items() if table.get("enabled", True)}
    )
    package_folders = PackageRecord.read(settings.data_dir).list_folders()
    manifests = checked
    if manifests is None:
        discover_apps(errors)
        folder = folder or settings.manifests_dir
        manifests = check_manifests(
            [],
            installation=folder if folder.is_dir() else None,
            package_folders=package_folders,
        )
    installed = {entry.name for entry in entry_points(group=_GROUP)} | list_python_apps(
        package_folders
    )
    files = {manifest.name: path for path, manifest in manifests.items() if manifest.kind == "App"}
    for name in tables:
        if name not in installed | set(files):
            raise exceptions.AppNotFound(
                f"druks.toml or a secret file configures the app {name!r}, and no installed "
                f"package and no App file provides it. Remove [apps.{name}] and each file "
                f"apps.{name}.*."
            )
    step_files = {
        manifest.name: manifest for manifest in manifests.values() if manifest.kind == "Step"
    }
    workflow_files = {
        manifest.name: manifest for manifest in manifests.values() if manifest.kind == "Workflow"
    }
    watchers = [manifest for manifest in manifests.values() if manifest.kind == "Watcher"]
    if has_app_server:
        for manifest in manifests.values():
            if manifest.kind == "Service":
                manifest_loader.declare_service(manifest)
        return manifests
    for name, path in files.items():
        if name not in disabled:
            manifest_loader.declare_app(manifests[path], step_files, workflow_files, watchers)
    for manifest in manifests.values():
        if manifest.kind == "Workflow":
            manifest_loader.declare_workflow_file(manifest, step_files, workflow_files, watchers)
        elif manifest.kind == "Service":
            manifest_loader.declare_service(manifest)
        elif manifest.kind == "Step" and manifest.prompt:
            manifest_loader.declare_step_file(manifest)
    if watchers and files:
        # A watcher runs only when something takes its event. A Python subscriber, also
        # one in the package of an App file, connects when Python imports its module.
        discover_apps(errors)
    for manifest in watchers:
        manifest_loader.declare_watcher(manifest)
    for name, table in tables.items():
        app = registry.app_registry.get(name)
        fields = app.settings_model.model_fields if app and app.settings_model else {}
        for field in set(table) - {"enabled"}:
            if field not in fields or field_kind(fields[field]) != "secret":
                raise exceptions.SecretFileError(
                    f"The file apps.{name}.{field} in DRUKS_SECRETS_DIR names no Secret "
                    "setting of an enabled app. Remove the file."
                )
    return manifests


@contextmanager
def collect_error(name: str, errors: dict[str, Exception] | None) -> Iterator[None]:
    """Put an error of the block in ``errors`` under ``name``, the name of an app. With no
    ``errors``, the error goes to the caller."""
    try:
        yield
    except Exception as error:
        if errors is None:
            raise
        errors[name] = error


def register_enabled_apps(
    disabled: set[str], errors: dict[str, Exception] | None = None, *, is_builtin_only: bool = False
) -> None:
    """Register each installed Python app that is not in ``disabled``. ``errors`` takes
    the error of an app that fails, as ``load_installed_apps`` says. With ``is_builtin_only``,
    only the apps that ship with Druks."""
    for entry in entry_points(group=_GROUP):
        if entry.name in disabled:
            continue
        if is_builtin_only and not entry.module.startswith("druks."):
            continue
        with collect_error(entry.name, errors):
            app = entry.load()
            if not (isinstance(app, type) and issubclass(app, App)):
                raise TypeError(f"app entry point {entry.name!r} is not an App")
            if app.name != entry.name:
                raise exceptions.MalformedApp(
                    f"app {entry.name!r} entry point resolves to an App named "
                    f"{app.name!r} — the entry-point name must match App.name"
                )
            registry.app_registry.register(app)


def register_enabled_services(enabled: set[str]) -> None:
    """Import each service of ``druks.services`` that is in ``enabled``, the services that
    druks.toml names and leaves on, so that its card registers with no app. The start and
    ``druks check manifest`` both call this, so that the two know the same services."""
    for slug in enabled:
        package = f"druks.services.{slug}"
        if importlib.util.find_spec(package):
            importlib.import_module(package)


def discover_apps(errors: dict[str, Exception] | None = None) -> None:
    """Import the models and the modules of each registered app. A service and an event
    register when Python imports the module that declares them, and a manifest file can
    name each one. The start and ``druks check manifest`` both call this, so that the
    two refuse the same files. ``errors`` takes the error of an app that fails, as
    ``load_installed_apps`` says. An app that is in ``errors`` is not imported again."""
    for app in registry.app_registry.all():
        if errors and app.name in errors:
            continue
        with collect_error(app.name, errors):
            import_app_models(app)
            app.discover()
    discover_services()


def discover_services() -> None:
    """Import the webhooks of each service of ``druks.services`` that is in the
    installation: one that an app imports, or one that druks.toml names. The check of the
    manifest files adds each one that a file names. A service that nothing uses stays out,
    with the library that it needs."""
    for info in pkgutil.iter_modules(services.__path__, prefix="druks.services."):
        if info.ispkg and info.name in sys.modules:
            registry.autodiscover(info.name)


def load_app(name: str) -> type[App]:
    """Load one installed app without the web app: resolve its entry point,
    register its tables, and import its capability modules so its workflows,
    routes, subscribers, and webhooks self-register. Returns the ``App``
    class, with every surface then enumerable off it (``workflows()``,
    ``routers()``, ``capability_modules()``, ``settings_model``,
    ``migrations_dir()``). The load path used by the CLI, tests, and evals —
    no FastAPI, nothing mounted.

    Fails loudly and by name: an uninstalled package raises ``AppNotFound``;
    an entry point that doesn't resolve to an ``App`` raises
    ``MalformedApp``; the app's own code raising on import raises
    ``AppImportError``; a declared subject that fails the read-side contract
    raises ``AppSubjectContractError``; a page table a request could not
    resolve raises ``PageRouteError``."""
    app = resolve_app(name)
    try:
        import_app_models(app)
        app.discover()
    except Exception as error:
        raise exceptions.AppImportError(f"app {name!r} failed to import: {error}") from error
    # Outside the try: a contract break is not an import error.
    app.subjects()
    app.navigation_pages()
    app.operations()
    return app


def _tables_declared_in(package: str) -> set[str]:
    # A table belongs to whoever declared its model, not to whoever happened to import
    # it first: an app entry module pulls its own models in, and a sibling's.
    return {
        mapper.local_table.name
        for mapper in models.Base.registry.mappers
        if mapper.class_.__module__.startswith(f"{package}.") and mapper.local_table is not None
    }


def import_app_models(only: type[App] | None = None) -> None:
    """Import apps' ``<package>.models`` so their tables register on the shared
    metadata before ``create_all`` or autogenerate. Defaults to every installed
    app (boot, migrations); pass ``only`` to register a single app's tables
    for a headless load. A separately-shipped app's tables must carry its
    ``<name>_`` prefix, so that its schema cannot collide with core or with another
    app. An unprefixed table fails the load. Builtin apps are exempt: their schema is
    core's."""
    selected = [only] if only else registry.iter_apps()
    for app in selected:
        name = f"{app.package}.models"
        if not importlib.util.find_spec(name):
            continue
        importlib.import_module(name)
        misnamed = sorted(
            table
            for table in _tables_declared_in(app.package)
            if not table.startswith(app.table_prefix)
        )
        if misnamed and app.prefix_tables and not app.builtin:
            raise ValueError(
                f"app {app.name!r} tables must start with {app.table_prefix!r}: {misnamed}"
            )


def mount(api: "FastAPI", app: type[App], modules: list["ModuleType"]) -> None:
    """Mount one discovered app under ``/api/<name>`` and ``/app/<name>``.
    The prefix and the identity gate are the loader's — no app hook can
    override them."""
    # Local, matching get_routers: the loader stays importable headlessly.
    from fastapi import Depends
    from fastapi.staticfiles import StaticFiles

    from druks.accounts.dependencies import current_account
    from druks.chat.dependencies import current_conversation
    from druks.teams.dependencies import require_app_access

    prefix = f"/api/{app.name}"
    for router in app.get_routers(modules):
        api.include_router(
            router,
            prefix=prefix,
            tags=[app.name],
            dependencies=[
                Depends(current_account),
                Depends(current_conversation),
                Depends(require_app_access(app)),
            ],
        )
    dist = app.frontend_dist()
    if dist:
        # /app, not /api: unknown /api/* paths stay JSON 404s.
        if app.app_server:
            # An install removes this route again, and a frontend route of FastAPI stays.
            api.mount(f"/app/{app.name}", StaticFiles(directory=dist))
        else:
            api.frontend(f"/app/{app.name}", directory=dist)


def load(api: "FastAPI") -> None:
    """API boot: for each app — discover, validate subjects and pages, mount. Then mount
    the start of each Workflow file, for each account that is signed in."""
    # Local, as in mount: the loader stays importable headlessly.
    from fastapi import Depends

    from druks.accounts.dependencies import current_account
    from druks.chat.dependencies import current_conversation
    from druks.manifests.actions import get_workflow_routes

    # The table-prefix check runs here, not just in makemigrations — an author
    # who hand-writes migrations still can't boot with an unprefixed table.
    import_app_models()
    for app in registry.iter_apps():
        modules = app.discover()
        app.subjects()
        app.navigation_pages()
        app.operations()
        mount(api, app, modules)
    discover_services()
    api.include_router(
        get_workflow_routes(),
        dependencies=[Depends(current_account), Depends(current_conversation)],
    )
