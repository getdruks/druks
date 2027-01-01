"""The connection of web to an app server: what web declares of it, the connection at the start of
web, and the switch of the running web to another app server."""

import asyncio
import json
import sys
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI

from druks import registry, workflows
from druks.app_server import constants
from druks.app_server.apps import AppServerWorkflow, connect_app_server, declare_manifest
from druks.app_server.client import AppServerClient
from druks.app_server.events import connect_events, disconnect_events
from druks.durable import engine as durable_engine
from druks.manifests import loader as manifest_loader
from druks.manifests import spec, watchers
from druks.mcp.server import check_agent_tools
from druks.settings import Settings, get_settings

from . import secrets
from .datastructures import AppServerDeclaration, WebState
from .packages import PackageRecord


class ConnectedAppServer:
    """The app server that web is connected to, and what it declared in web, which the next
    install removes."""

    def __init__(self) -> None:
        # The one client of the process. Each class of an app of the app server holds it, and an
        # install sends it to the new app server, so a run that goes on calls the new app server
        # at its next try.
        self.client: AppServerClient | None = None
        self.declaration = AppServerDeclaration()

    def declare(
        self,
        api: FastAPI,
        manifest: dict,
        package_folders: list[Path],
        code_changed_at: Mapping[str, datetime],
    ) -> None:
        """Declare the apps of ``manifest`` in web, with the frontends of ``package_folders`` and
        the times of ``code_changed_at``, and keep each thing that this adds."""
        workflows_before = registry.workflow_registry.all()
        instructions_before = registry.instruction_registry.all()
        webhooks_before = registry.webhook_registry.all()
        routes = list(api.router.routes)
        connect_app_server(api, self.client, manifest, package_folders, code_changed_at)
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
        self.declaration = AppServerDeclaration(
            manifest=manifest,
            apps=[
                registry.get_app(app["name"])
                for app in manifest["apps"]
                if app["status"] == "loaded"
            ],
            workflows=[
                workflow
                for workflow in registry.workflow_registry.all()
                if all(workflow is not old for old in workflows_before)
            ],
            instructions=[
                instruction
                for instruction in registry.instruction_registry.all()
                if all(instruction is not old for old in instructions_before)
            ],
            webhooks=[
                webhook
                for webhook in registry.webhook_registry.all()
                if all(webhook is not old for old in webhooks_before)
            ],
            routes=added,
        )

    def remove_declared(self, api: FastAPI) -> None:
        """Remove from web each thing that the app server declared there."""
        disconnect_events()
        scheduled = list(self.declaration.workflows)
        for app in self.declaration.apps:
            scheduled += app.workflows.all()
            registry.app_registry.remove(app)
            registry.forget_app(app)
            # The package of an app of the app server is only a name.
            del sys.modules[app.package]
        for workflow in self.declaration.workflows:
            registry.workflow_registry.remove(workflow)
        for instruction in self.declaration.instructions:
            registry.instruction_registry.remove(instruction)
        for webhook in self.declaration.webhooks:
            registry.webhook_registry.remove(webhook)
        for workflow in scheduled:
            durable_engine.remove_schedule(workflow.kind)
        api.router.routes[:] = [
            route
            for route in api.router.routes
            if all(route is not old for old in self.declaration.routes)
        ]
        self.declaration = AppServerDeclaration()

    def read_state(self, api: FastAPI) -> WebState:
        """What a switch changes in web, as it is now, for ``restore_state``."""
        return WebState(
            client_target=self.client
            and (self.client.url, self.client.release, self.client.secret),
            declaration=self.declaration,
            registries={
                registry.app_registry: registry.app_registry.all(),
                registry.workflow_registry: registry.workflow_registry.all(),
                registry.instruction_registry: registry.instruction_registry.all(),
                registry.webhook_registry: registry.webhook_registry.all(),
                registry.service_registry: registry.service_registry.declared(),
            },
            routes=list(api.router.routes),
            modules={
                name: module
                for name, module in sys.modules.items()
                if name.startswith("druks_app_server_")
            },
            openapi=getattr(api.state, "app_server_openapi", ({}, {})),
        )

    def restore_state(self, api: FastAPI, state: WebState) -> None:
        """Make web as ``read_state`` found it, after a switch that failed."""
        # The address first: each later line can fail, and web must not call the new app server.
        if state.client_target:
            url, release, secret = state.client_target
            self.client.switch_to(url, release=release, secret=secret)
        else:
            self.client = None
            watchers.configure_app_server(None)
        # Also what web declared of the new manifest before the failure.
        disconnect_events()
        apps = state.registries[registry.app_registry]
        for app in registry.app_registry.all():
            if all(app is not old for old in apps):
                registry.forget_app(app)
        for each, items in state.registries.items():
            each.clear()
            for item in items:
                each.register(item)
        for app in apps:
            registry.register_app(app)
        for name in [name for name in sys.modules if name.startswith("druks_app_server_")]:
            del sys.modules[name]
        sys.modules.update(state.modules)
        api.router.routes[:] = state.routes
        api.state.app_server_openapi = state.openapi
        api.openapi_schema = None
        self.declaration = state.declaration
        if self.declaration.manifest:
            connect_events(self.declaration.manifest)
            # The schedule of a workflow of the app server of before, and what web knows of its
            # tools.
            workflows.register_workflows()
            check_agent_tools(api)


connected_app_server = ConnectedAppServer()


def is_waiting_for_app_server() -> bool:
    """Whether this installation has an app server that web is not connected to yet. In that
    time web knows no run and no route of an app of the app server."""
    return bool(get_settings().app_server_image) and not connected_app_server.declaration.manifest


async def wait_for_app_server() -> None:
    """Return when web knows the apps of the app server. It is no checkpoint, so a workflow can call
    it, and a replay waits only when web is not connected then."""
    while is_waiting_for_app_server():
        await asyncio.sleep(0.5)


def read_app_server(settings: Settings) -> dict | None:
    """Which app server the last install left: its id, its address, its host at Drukbox, its image,
    its release, and the digest of each file that it got. None before the first install. What
    the app server declares is only in the app server, and web asks it."""
    path = settings.data_dir / constants.APP_SERVER_FILE
    if path.is_file():
        return json.loads(path.read_text())


def make_client(settings: Settings, app_server: dict) -> AppServerClient:
    secret = secrets.get_app_server_secret(settings, app_server["app_server_id"]).encode()
    return AppServerClient(app_server["url"], release=app_server["release"], secret=secret)


def read_app_server_manifest(settings: Settings, app_server: dict) -> dict:
    """What ``app_server`` declares, for the start of web, where no event loop serves yet. Raise
    ``AppServerDownError`` when the app server gives no manifest in a few seconds."""
    return make_client(settings, app_server).read_manifest_at_start()


def declare_app_server_apps(settings: Settings) -> None:
    """Declare the apps of the app server that runs in a command of ``druks``, which serves no
    route. Nothing before the first install. Raise ``AppServerDownError`` as
    ``read_app_server_manifest`` does."""
    if app_server := read_app_server(settings):
        declare_manifest(
            make_client(settings, app_server), read_app_server_manifest(settings, app_server)
        )


def connect_running_app_server(
    api: FastAPI, settings: Settings, app_server: dict, manifest: dict
) -> None:
    """Declare the apps of ``manifest``, which the running ``app_server`` gave, while web starts:
    before it builds its tools, and before DBOS recovers the runs."""
    connected_app_server.client = make_client(settings, app_server)
    package_record = PackageRecord.read(settings.data_dir)
    connected_app_server.declare(
        api,
        manifest,
        package_record.list_folders(),
        package_record.read_code_change_times(),
    )


def declare_watchers(checked_files: dict[Path, spec.Manifest]) -> None:
    """Make the workflow of each Watcher file of ``checked_files`` again, as the check of the
    folder read them. A watcher runs only when something takes its event, so this comes after
    the apps of the app server are declared."""
    for workflow in registry.workflow_registry.all():
        if getattr(workflow, "watcher", None):
            registry.workflow_registry.remove(workflow)
            durable_engine.remove_schedule(workflow.kind)
    for file in checked_files.values():
        if file.kind == "Watcher":
            manifest_loader.declare_watcher(file)


def set_workflow_files(checked_files: dict[Path, spec.Manifest]) -> None:
    """Give the class of each workflow of the app server its Workflow file of ``checked_files``, as
    the check of the folder read it. The Workflows page lists a workflow by its file."""
    for file in checked_files.values():
        workflow = registry.get_workflow(file.name) if file.kind == "Workflow" else None
        # The app server did not load the file of an app that failed there.
        if workflow and issubclass(workflow, AppServerWorkflow) and workflow._file:
            workflow.manifest = file


def switch_to_app_server(
    api: FastAPI,
    app_server: dict,
    manifest: dict,
    checked_files: dict[Path, spec.Manifest],
    package_record: PackageRecord,
) -> WebState:
    """Let the running web use ``app_server``, which answered ``manifest`` to the files of
    ``checked_files``, with the packages of ``package_record``. Return what web was before, for
    ``restore_state``. The caller then updates the tools, the schedules and the runs.

    Nothing awaits here, so no request sees a half of the change. A failure leaves web on
    the app server of before."""
    settings = get_settings()
    client = make_client(settings, app_server)
    package_folders = package_record.list_folders()
    code_changed_at = package_record.read_code_change_times()
    state = connected_app_server.read_state(api)
    if connected_app_server.client:
        connected_app_server.client.switch_to(
            client.url, release=client.release, secret=client.secret
        )
    else:
        connected_app_server.client = client
    try:
        connected_app_server.remove_declared(api)
        connected_app_server.declare(api, manifest, package_folders, code_changed_at)
        set_workflow_files(checked_files)
        # The services of the files take the place of the ones that web holds, and a service
        # whose file is gone goes too.
        for service in registry.service_registry.declared():
            if service.__module__.startswith("druks_manifest_"):
                registry.service_registry.remove(service)
        for file in checked_files.values():
            if file.kind == "Service":
                manifest_loader.declare_service(file)
        declare_watchers(checked_files)
        workflows.register_workflows()
        # Two tools with one name, or a tool with no text, refuse the files here, where
        # web can still go back.
        check_agent_tools(api)
    except BaseException:
        connected_app_server.restore_state(api, state)
        raise
    return state
