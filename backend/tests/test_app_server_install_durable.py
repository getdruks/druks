"""An install: core starts a new app server with the files of the folder, changes the tables,
and moves the running web to the app server. The app servers of these tests are processes."""

# A test takes a fixture of test_app_server as a parameter of the same name.
# ruff: noqa: F811

import asyncio
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import (
    IDENTITY_HEADER,
    connect_provider,
    connect_service,
    snapshot_apps,
    snapshot_webhooks,
)
from dbos import DBOS
from dbos._dbos import _get_or_create_dbos_registry
from druks import workflows
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.api import server
from druks.app_server import actions, constants, events, signature
from druks.app_server.client import AppServerClient
from druks.app_server.constants import STARTING
from druks.app_server.exceptions import AppServerDownError, InstallError
from druks.app_server.install import connection, hosts, install, packages, secrets
from druks.app_server.install.connection import (
    connect_running_app_server,
    connected_app_server,
    read_app_server,
    read_app_server_manifest,
    switch_to_app_server,
)
from druks.app_server.install.database import get_app_server_login_name, get_tables_login_name
from druks.app_server.install.datastructures import AppServerDeclaration, WebState
from druks.app_server.install.packages import PackageRecord
from druks.app_server.routes import add_openapi_documents
from druks.database import _ALEMBIC_INI, configure_session, get_session, session_scope
from druks.durable import Run, RunState
from druks.durable import engine as durable_engine
from druks.durable.constants import FILE_CHANGED_FAILURE, TASK_QUEUE
from druks.durable.engine import (
    configure_engine,
    get_dbos_client,
    init_dbos,
    launch,
    shutdown,
    trigger_schedule,
)
from druks.durable.exceptions import FatalError
from druks.harnesses.providers import AnthropicProvider
from druks.manifests import watchers
from druks.manifests.exceptions import ManifestError
from druks.manifests.folder import change_file, read_folder
from druks.manifests.routes import router as workflows_router
from druks.mcp.gateway.routes import router as gateway_router
from druks.mcp.server import create_mcp_app
from druks.notifications.models import Notification
from druks.registry import (
    app_registry,
    get_workflow,
    instruction_registry,
    service_registry,
    webhook_registry,
    workflow_registry,
)
from druks.settings import Settings, configure_settings, get_settings
from druks.testing import TEST_REDIS_URL, asgi_client, init_db, worker_name
from fastapi import HTTPException
from sqlalchemy import NullPool, create_engine, inspect, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy_encrypted_field.utils import encrypt
from test_app_server import apps_engine, get_environment, get_free_port  # noqa: F401
from test_app_server_durable import run_to_end, start, wait_for
from test_app_server_packages import (
    ORDERS_SERVICE,
    ORDERS_WATCHER,
    commit_files,
    commit_package,
)
from web_pages import make_api

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_app_server_install_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"

pytestmark = pytest.mark.asyncio(loop_scope="module")

GREET = """\
apiVersion: druks/v1
kind: Workflow
name: greet-a-guest
inputs:
  - {name: person, type: text}
runs:
  onDemand: true
steps:
  - name: greet
    outputs: [{name: greeting, type: text, value: "Hello {{ workflow.person }}"}]
outputs:
  - {name: greeting}
"""
# A workflow that waits for a person.
CONFIRM = """\
apiVersion: druks/v1
kind: Workflow
name: confirm-a-guest
inputs:
  - {name: person, type: text}
runs:
  onDemand: true
steps:
  - {name: confirm, ask: [person]}
  - name: greet
    outputs: [{name: greeting, type: text, value: "Confirmed {{ workflow.person }}"}]
outputs:
  - {name: greeting}
"""
JOTTER = """\
apiVersion: druks/v1
kind: App
name: jotter
description: Keeps short notes.
records:
  - name: Jot
    fields:
      - {name: title, type: text, key: true}
      - {name: body, type: text}
"""
NOTE_ORDERS = """\
apiVersion: druks/v1
kind: Workflow
name: note-new-orders
runs:
  onEvent:
    acme_orders.order_created: {}
inputs:
  - {name: order_id, type: text}
steps:
  - name: write
    outputs: [{name: note, type: text, value: "Order {{ workflow.order_id }}"}]
outputs: [{name: note}]
"""
# The proof app of the suite is installed in the process of each app server. It has a secret
# setting, so it does not load there.
WITHOUT_PROOF_APP = {"field_notes": {"enabled": False}}


class Stranger(BaseHTTPRequestHandler):
    """A server at the address of an app server that answers a manifest with no signature."""

    def do_GET(self) -> None:
        body = b'{"apps": [], "workflows": []}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


class AppServers:
    """The app servers that the installs of a test start, in the place of Drukbox."""

    def __init__(self, folder: Path, database_url: str) -> None:
        self.folder = folder
        self.database_url = database_url
        self.kept: list[str] = []
        self.processes: dict[str, subprocess.Popen] = {}
        self.has_own_python = False
        (folder / "site").mkdir()

    async def start(self, settings: Settings, app_server_id: str, release: str) -> dict:
        port = get_free_port()
        serve = ["apps", "serve", "--host", "127.0.0.1", "--port", str(port), "--release", release]
        environment = get_environment(self.folder, self.database_url) | {
            "DRUKS_APP_SERVER_SECRET": secrets.get_app_server_secret(settings, app_server_id),
            "DRUKS_SECRETS_KEY": secrets.get_app_server_encryption_keys(settings),
        }
        python = sys.executable
        if self.has_own_python:
            python = str(self._make_python(self.folder / app_server_id))
            environment["UV_OFFLINE"] = "1"
        with (self.folder / f"{app_server_id}.log").open("w") as log:
            self.processes[app_server_id] = subprocess.Popen(
                [python, "-m", "druks.cli", *serve],
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        return {"url": f"http://127.0.0.1:{port}", "host_id": app_server_id}

    def _make_python(self, folder: Path) -> Path:
        """A Python with the packages of the suite, in which an app server can install others."""
        packages_folder = Path(sysconfig.get_path("purelib"))
        own_folder = folder / packages_folder.relative_to(sys.prefix)
        own_folder.mkdir(parents=True)
        for path in packages_folder.iterdir():
            if path.suffix == ".dist-info":
                # uv does not see a package whose folder is a link.
                shutil.copytree(path, own_folder / path.name, copy_function=os.symlink)
            else:
                (own_folder / path.name).symlink_to(path)
        (folder / "bin").mkdir()
        python = folder / "bin" / "python"
        python.symlink_to(Path(sys.prefix) / "bin" / "python")
        shutil.copy(Path(sys.prefix) / "pyvenv.cfg", folder)
        return python

    async def keep(self, settings: Settings, app_server: dict) -> None:
        self.kept.append(app_server["host_id"])

    async def stop(self, settings: Settings, app_server: dict) -> None:
        process = self.processes.pop(app_server["host_id"])
        process.terminate()
        process.wait(timeout=30)

    def end(self) -> None:
        for process in self.processes.values():
            process.terminate()
            process.wait(timeout=30)


@pytest.fixture(scope="module")
async def installation(apps_engine, tmp_path_factory):
    """A web with a launched engine and an app server, which the first install of the manifests
    folder with its three files made. ``first`` is what that install did."""
    original_settings = get_settings()
    registries = (
        app_registry,
        workflow_registry,
        instruction_registry,
        webhook_registry,
        service_registry,
    )
    found = [(registry, dict(registry._items)) for registry in registries]
    schedules = list(durable_engine._workflow_schedules)
    restore_apps = snapshot_apps()
    restore_webhooks = snapshot_webhooks()
    with psycopg.connect(f"{PG_BASE}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {DB}")
    schema_engine = create_engine(URL)
    init_db(schema_engine)
    schema_engine.dispose()
    engine = create_async_engine(URL, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)
    web_apps_engine = create_async_engine(apps_engine.url, poolclass=NullPool)
    actions.configure_apps_engine(web_apps_engine)
    data_dir = tmp_path_factory.mktemp("data")
    settings = Settings(  # pyright: ignore[reportCallIssue]
        database_url=URL,
        apps_database_url=apps_engine.url.render_as_string(hide_password=False),
        data_dir=data_dir,
        redis_url=TEST_REDIS_URL,
        identity={"mode": "header", "header": IDENTITY_HEADER},
        apps=WITHOUT_PROOF_APP,
        DRUKS_APP_SERVER_IMAGE="the image of Druks",
    )
    configure_settings(settings)
    settings.manifests_dir.mkdir()
    files = {"greet.yaml": GREET, "confirm.yaml": CONFIRM, "jotter.yaml": JOTTER}
    for name, file in files.items():
        (settings.manifests_dir / name).write_text(file)
    get_dbos_client.cache_clear()
    async with session_scope(engine) as session:
        session.add(Account(username="op@example.com", is_default=True, timezone="Asia/Kolkata"))
        await session.flush()
        await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "token"}})
    init_dbos()
    await launch()
    web = make_api()
    web.include_router(install.router)
    web.include_router(gateway_router)
    web.include_router(workflows_router)

    # As in web, the route of each unknown path is the last one.
    @web.api_route("/api/{path:path}", methods=["GET", "POST"], include_in_schema=False)
    async def api_not_found(path: str) -> None:
        raise HTTPException(status_code=404, detail=f"Unknown API path: /api/{path}")

    # As web does at its start, when it has no app server yet.
    add_openapi_documents(web, {})
    create_mcp_app(web)
    started = AppServers(
        tmp_path_factory.mktemp("app_servers"), apps_engine.url.render_as_string(False)
    )
    patches = pytest.MonkeyPatch()
    patches.setattr(hosts, "start_app_server", started.start)
    patches.setattr(hosts, "keep_app_server", started.keep)
    patches.setattr(hosts, "stop_app_server", started.stop)
    try:
        # Each test of the module runs on the app server of this install, or of a later one. A
        # worker of the suite can get any of the tests, so none of them makes the first app server.
        first = await install.install(web)
        yield SimpleNamespace(
            engine=engine, web=web, app_servers=started, settings=settings, first=first
        )
    finally:
        patches.undo()
        started.end()
        shutdown()
        connected_app_server.client = None
        connected_app_server.declaration = AppServerDeclaration()
        actions.configure_apps_engine(None)
        watchers.configure_app_server(None)
        await web_apps_engine.dispose()
        await engine.dispose()
        configure_settings(original_settings)
        for registry, items in found:
            registry._items.clear()
            registry._items.update(items)
        durable_engine._workflow_schedules[:] = schedules
        restore_apps()
        restore_webhooks()
        events.disconnect_events()
        for name in [name for name in sys.modules if name.startswith("druks_app_server_")]:
            del sys.modules[name]
        with apps_engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS jotter_jot"))


@pytest.fixture
async def client(installation):
    async with asgi_client(installation.web) as client:
        client.headers[IDENTITY_HEADER] = "op@example.com"
        yield client


@pytest.fixture
async def admin(installation) -> dict[str, str]:
    """The headers of a request of an admin."""
    async with session_scope(installation.engine) as session:
        account = await Account.get_or_create(session, "admin@example.com")
        await account.set_role(Role.ADMIN)
    return {IDENTITY_HEADER: "admin@example.com"}


@pytest.fixture
async def folder(installation):
    """The manifests folder. After the test it has the files of before again, and the app server
    serves them."""
    files = install.read_file_texts(installation.settings.manifests_dir)
    yield installation.settings.manifests_dir
    for path in installation.settings.manifests_dir.glob("*.yaml"):
        path.unlink()
    for name, file in files.items():
        (installation.settings.manifests_dir / name).write_text(file)
    # A test that failed can leave a package, which an app server with the Python of the suite would
    # install there.
    shutil.rmtree(installation.settings.data_dir / constants.PACKAGES_FOLDER, ignore_errors=True)
    health = await connected_app_server.client.get_health()
    if health["files"] != packages.get_files_digest(files, ["field_notes"]):
        await install.install(installation.web, is_risk_confirmed=True)


@pytest.fixture
def with_proof_app(installation):
    """druks.toml no longer turns off the proof app."""
    configure_settings(installation.settings.model_copy(update={"apps": {}}))
    yield
    configure_settings(installation.settings)


async def read_output(run: Run) -> object:
    return (await DBOS.get_workflow_status_async(run.id)).output


async def greet(installation) -> object:
    run = await run_to_end(installation.engine, "greet-a-guest", person="Ada")
    return await read_output(run)


async def answer(client, run_id: str) -> None:
    answered = await client.post(f"/api/runs/{run_id}/resume", json={"control": "continue"})
    assert answered.status_code == 204, answered.text


async def test_the_first_install_starts_an_app_server_with_the_files_and_makes_their_tables(
    installation, apps_engine, folder
):
    done = installation.first

    assert done["apps"] == ["jotter"]
    assert done["workflows"] == ["confirm-a-guest", "greet-a-guest"]
    assert [statement.split(" (")[0] for statement in done["table_changes"]] == [
        "CREATE TABLE jotter_jot"
    ]
    assert await greet(installation) == {"greeting": "Hello Ada"}
    assert "jotter_jot" in inspect(apps_engine).get_table_names()
    app_server = read_app_server(installation.settings)
    assert set(installation.app_servers.processes) == {app_server["host_id"]}
    assert connected_app_server.client.url == app_server["url"]


async def test_an_install_goes_live_in_the_running_web(installation, client, folder):
    engine = installation.engine
    old_app_server = read_app_server(installation.settings)
    changed_run = await start(engine, "confirm-a-guest", person="Bo")
    await wait_for(engine, changed_run, RunState.PARKED)
    (folder / "check.yaml").write_text(CONFIRM.replace("confirm-a-guest", "check-a-guest"))
    await install.install(installation.web)
    unchanged_run = await start(engine, "check-a-guest", person="Cy")
    await wait_for(engine, unchanged_run, RunState.PARKED)

    (folder / "greet.yaml").write_text(GREET.replace("Hello", "Good day"))
    (folder / "confirm.yaml").write_text(CONFIRM.replace("Confirmed", "Welcome"))
    (folder / "wave.yaml").write_text(
        GREET.replace("greet-a-guest", "wave-goodbye").replace("Hello", "Bye")
    )
    done = await install.install(installation.web)

    assert await greet(installation) == {"greeting": "Good day Ada"}
    # A new file has its workflow, its route and its tool.
    started = await client.post("/api/workflows/wave-goodbye/start", json={"person": "Di"})
    assert started.status_code == 202, started.text
    assert installation.web.state.chat_commands["wave-goodbye"] in (
        installation.web.state.tool_parameters
    )
    # The run of the changed file ends, and the one of the other file goes on in the new app server.
    assert done["cancelled_runs"] == 1
    cancelled = await wait_for(engine, changed_run, RunState.CANCELLED)
    assert cancelled.failure == FILE_CHANGED_FAILURE
    await answer(client, unchanged_run)
    finished = await wait_for(engine, unchanged_run, RunState.FINISHED, RunState.FAILED)
    assert await read_output(finished) == {"greeting": "Confirmed Cy"}, finished.failure
    app_server = read_app_server(installation.settings)
    assert (
        set(installation.app_servers.processes)
        == {app_server["host_id"]}
        != {old_app_server["host_id"]}
    )

    (folder / "wave.yaml").unlink()
    await install.install(installation.web)

    assert not get_workflow("wave-goodbye")
    gone = await client.post("/api/workflows/wave-goodbye/start", json={"person": "Di"})
    assert gone.status_code == 404
    assert "wave-goodbye" not in installation.web.state.chat_commands


async def test_a_file_that_the_check_refuses_changes_nothing(installation, folder):
    before = await greet(installation)
    app_server = read_app_server(installation.settings)
    (folder / "greet.yaml").write_text(GREET.replace("type: text}", "type: nonsense}", 1))

    with pytest.raises(ManifestError, match="'nonsense' names no type"):
        await install.install(installation.web)

    assert await greet(installation) == before
    assert read_app_server(installation.settings) == app_server
    assert set(installation.app_servers.processes) == {app_server["host_id"]}


async def test_an_app_that_does_not_load_refuses_the_install_until_druks_toml_turns_it_off(
    installation, with_proof_app
):
    app_server = read_app_server(installation.settings)
    with pytest.raises(InstallError) as refused:
        await install.install(installation.web)

    assert str(refused.value).startswith("The app field_notes does not load in the app server:")
    assert set(installation.app_servers.processes) == {app_server["host_id"]}

    # The start of web takes the other apps, so that one app does not stop each of them.
    done = await install.install(installation.web, needs_all_apps=False)

    assert list(done["failed_apps"]) == ["field_notes"]
    assert done["apps"] == ["jotter"]
    failed = read_app_server(installation.settings)

    # The operator turns the app off, and starts web again.
    configure_settings(installation.settings)
    await install.ensure_app_server(installation.web)

    assert read_app_server(installation.settings)["app_server_id"] != failed["app_server_id"]
    assert [app["name"] for app in connected_app_server.declaration.manifest["apps"]] == ["jotter"]


async def test_the_requests_wait_only_for_a_change_that_the_app_server_of_before_cannot_live_with(
    installation, folder, apps_engine, monkeypatch
):
    held = []
    hold = AppServerClient.hold_requests
    monkeypatch.setattr(
        AppServerClient, "hold_requests", lambda client: held.append(client.url) or hold(client)
    )

    (folder / "jotter.yaml").write_text(JOTTER + "      - {name: mood, type: text}\n")
    added = await install.install(installation.web)

    assert added["table_changes"] == ["ALTER TABLE jotter_jot ADD COLUMN mood VARCHAR"]
    assert not held
    assert not added["table_backups"]

    with apps_engine.begin() as connection:
        connection.execute(text("INSERT INTO jotter_jot (title) VALUES ('zero')"))
    (folder / "jotter.yaml").write_text(JOTTER.replace(", key: true", ""))
    old_app_server = connected_app_server.client.url
    with pytest.raises(InstallError) as refused:
        await install.install(installation.web)
    assert "DROP CONSTRAINT jotter_jot_title_key: ban-drop-constraint: " in str(refused.value)
    assert "run `druks apps install --confirm`" in str(refused.value)
    assert inspect(apps_engine).get_unique_constraints("jotter_jot")
    assert not held
    assert connected_app_server.client.url == old_app_server

    loosened = await install.install(installation.web, is_risk_confirmed=True)

    assert loosened["table_changes"] == [
        "ALTER TABLE jotter_jot ALTER COLUMN title DROP NOT NULL",
        "ALTER TABLE jotter_jot DROP CONSTRAINT jotter_jot_title_key",
    ]
    assert held == [old_app_server]
    [backup] = loosened["table_backups"]
    with apps_engine.connect() as connection:
        assert "zero" in connection.scalars(text(f"SELECT title FROM {backup}")).all()
    # The requests go on, to the new app server.
    assert await greet(installation) == {"greeting": "Hello Ada"}

    (folder / "jotter.yaml").write_text(JOTTER.replace("type: text}", "type: number}", 1))
    with apps_engine.begin() as connection:
        connection.execute(text("INSERT INTO jotter_jot (title) VALUES ('one')"))
    with pytest.raises(InstallError, match="changes the type of the field 'body'"):
        await install.install(installation.web)
    assert await greet(installation) == {"greeting": "Hello Ada"}


async def read_file(client, name: str, admin: dict[str, str]) -> dict:
    read = await client.get(f"/api/workflows/files/{name}", headers=admin)
    assert read.status_code == 200, read.text
    return read.json()


async def test_the_workflows_page_shows_the_workflows_that_the_app_server_runs(
    installation, client, admin, folder
):
    listed = (await client.get("/api/workflows", headers=admin)).json()["workflows"]
    for_member = (await client.get("/api/workflows")).json()["workflows"]
    page = await client.get("/api/workflows/greet-a-guest")
    run = await start(installation.engine, "confirm-a-guest", person="Bo")
    await wait_for(installation.engine, run, RunState.PARKED)
    waiting = (await client.get("/api/workflows/confirm-a-guest", headers=admin)).json()
    shown = await client.get(f"/api/runs/{run}")

    assert [(row["file"], row["state"]) for row in listed] == [
        ("confirm.yaml", "loaded"),
        ("greet.yaml", "loaded"),
    ]
    assert [row["manifest"]["name"] for row in for_member] == ["confirm-a-guest", "greet-a-guest"]
    assert page.status_code == 200, page.text
    assert page.json()["operations"][0]["path"] == "/api/workflows/greet-a-guest/start"
    assert waiting["runs"][0]["id"] == run
    assert [(step["name"], step["state"]) for step in shown.json()["steps"]] == [
        ("confirm", "waiting"),
        ("greet", "not_reached"),
    ]
    await client.post(f"/api/runs/{run}/cancel")


async def test_a_save_and_a_delete_of_the_workflows_page_go_live_at_once(
    installation, client, admin, folder
):
    # Someone changed another file on the server, and the install takes the whole folder.
    (folder / "confirm.yaml").write_text(CONFIRM.replace("Confirmed", "Welcome"))
    changed = GREET.replace("Hello", "Good day")
    opened = await read_file(client, "greet.yaml", admin)
    checked = await client.post(
        "/api/workflows/files/check", json={"text": changed, "file": "greet.yaml"}, headers=admin
    )

    saved = await client.put(
        "/api/workflows/files/greet.yaml",
        json={"text": changed, "changedAt": opened["changedAt"]},
        headers=admin,
    )

    assert checked.json()["otherChangedFiles"] == [{"file": "confirm.yaml", "kind": "Workflow"}]
    assert saved.status_code == 200, saved.text
    assert await greet(installation) == {"greeting": "Good day Ada"}
    assert install.list_changed_files() == []

    wave = GREET.replace("greet-a-guest", "wave-goodbye").replace("Hello", "Bye")
    created = await client.post("/api/workflows/files", json={"text": wave}, headers=admin)

    assert created.json() == {"file": "wave-goodbye.yaml"}
    started = await client.post("/api/workflows/wave-goodbye/start", json={"person": "Di"})
    assert started.status_code == 202, started.text
    page = (await client.get("/api/workflows/wave-goodbye", headers=admin)).json()
    assert (page["state"], page["otherChangedFiles"]) == ("loaded", [])

    deleted = await client.delete("/api/workflows/files/wave-goodbye.yaml", headers=admin)

    assert deleted.status_code == 204, deleted.text
    assert not get_workflow("wave-goodbye")
    assert not (folder / "wave-goodbye.yaml").exists()


async def test_a_save_that_the_install_refuses_changes_no_file(
    installation, client, admin, folder, monkeypatch
):
    app_server = read_app_server(installation.settings)
    opened = await read_file(client, "greet.yaml", admin)
    wave = GREET.replace("greet-a-guest", "wave-goodbye")

    async def refuse(client) -> None:
        raise InstallError("The new app server did not answer in 90 seconds.")

    with monkeypatch.context() as broken:
        broken.setattr(install, "_wait_until_app_server_answers", refuse)
        saved = await client.put(
            "/api/workflows/files/greet.yaml",
            json={"text": GREET.replace("Hello", "Hi"), "changedAt": opened["changedAt"]},
            headers=admin,
        )
        created = await client.post("/api/workflows/files", json={"text": wave}, headers=admin)
        deleted = await client.delete("/api/workflows/files/greet.yaml", headers=admin)

    for refused in (saved, created, deleted):
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == "The new app server did not answer in 90 seconds."
    # The file has its time of before, so the person saves again from the same editor.
    assert await read_file(client, "greet.yaml", admin) == opened
    assert not (folder / "wave-goodbye.yaml").exists()
    assert read_app_server(installation.settings) == app_server
    assert await greet(installation) == {"greeting": "Hello Ada"}


async def test_a_delete_of_a_broken_file_needs_no_valid_folder(installation, client, admin, folder):
    app_server = read_app_server(installation.settings)
    (folder / "first.yaml").write_text(GREET.replace("type: text}", "type: nonsense}", 1))
    (folder / "second.yaml").write_text("kind: Workflow\nname: second\n")

    deleted = await client.delete("/api/workflows/files/first.yaml", headers=admin)

    assert deleted.status_code == 204, deleted.text
    assert not (folder / "first.yaml").exists()
    assert read_app_server(installation.settings) == app_server

    # The other files pass the check without the last broken file, so the app server takes them.
    (folder / "greet.yaml").write_text(GREET.replace("Hello", "Hi"))
    deleted = await client.delete("/api/workflows/files/second.yaml", headers=admin)

    assert deleted.status_code == 204, deleted.text
    assert await greet(installation) == {"greeting": "Hi Ada"}


async def test_a_save_takes_an_app_that_failed_in_the_app_server_of_before(
    installation, client, admin, folder, with_proof_app
):
    await install.install(installation.web, needs_all_apps=False)
    opened = await read_file(client, "greet.yaml", admin)

    saved = await client.put(
        "/api/workflows/files/greet.yaml",
        json={"text": GREET.replace("Hello", "Hi"), "changedAt": opened["changedAt"]},
        headers=admin,
    )

    assert saved.status_code == 200, saved.text
    assert await greet(installation) == {"greeting": "Hi Ada"}


async def test_a_move_that_fails_leaves_web_on_the_app_server_of_before(
    installation, folder, monkeypatch
):
    app_server = read_app_server(installation.settings)
    (folder / "greet.yaml").write_text(GREET.replace("Hello", "Hi"))

    def fail(manifests) -> None:
        raise RuntimeError("no watcher declares")

    with monkeypatch.context() as broken:
        broken.setattr(connection, "declare_watchers", fail)
        with pytest.raises(RuntimeError, match="no watcher declares"):
            await install.install(installation.web)

    assert await greet(installation) == {"greeting": "Hello Ada"}
    assert connected_app_server.client.url == app_server["url"]
    assert read_app_server(installation.settings) == app_server
    assert set(installation.app_servers.processes) == {app_server["host_id"]}


async def test_a_commit_that_fails_after_the_move_takes_web_back(
    installation, folder, apps_engine, monkeypatch
):
    app_server = read_app_server(installation.settings)
    (folder / "greet.yaml").write_text(GREET.replace("Hello", "Hi"))
    (folder / "jotter.yaml").write_text(JOTTER.replace(", key: true", ""))
    switch = switch_to_app_server
    moved_to = []

    def switch_and_end_the_connection(*args) -> WebState:
        web_before = switch(*args)
        moved_to.append(connected_app_server.client.url)
        with apps_engine.begin() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = :login"
                ),
                {"login": get_tables_login_name(apps_engine.url.database)},
            )
        return web_before

    with monkeypatch.context() as broken:
        broken.setattr(connection, "switch_to_app_server", switch_and_end_the_connection)
        with pytest.raises(InstallError):
            await install.install(installation.web, is_risk_confirmed=True)

    assert moved_to and moved_to != [app_server["url"]]
    assert connected_app_server.client.url == app_server["url"]
    assert inspect(apps_engine).get_unique_constraints("jotter_jot")
    assert set(installation.app_servers.processes) == {app_server["host_id"]}
    # The requests that the install held go on.
    async with asyncio.timeout(60):
        assert await greet(installation) == {"greeting": "Hello Ada"}


async def test_a_failure_after_the_move_keeps_the_new_app_server_and_the_file_of_a_save(
    installation, client, admin, folder, monkeypatch, caplog
):
    old = read_app_server(installation.settings)
    opened = await read_file(client, "greet.yaml", admin)
    text = GREET.replace("Hello", "Hi")

    async def fail(*args) -> int:
        raise RuntimeError("no schedule applies")

    async def stop(settings, app_server) -> None:
        await installation.app_servers.stop(settings, app_server)
        raise ConnectionError("Drukbox is down")

    with monkeypatch.context() as broken:
        broken.setattr(install, "_update_web_after_switch", fail)
        broken.setattr(hosts, "stop_app_server", stop)
        saved = await client.put(
            "/api/workflows/files/greet.yaml",
            json={"text": text, "changedAt": opened["changedAt"]},
            headers=admin,
        )

    assert saved.status_code == 200, saved.text
    assert (folder / "greet.yaml").read_text() == text
    new = read_app_server(installation.settings)
    assert new["app_server_id"] != old["app_server_id"]
    assert set(installation.app_servers.processes) == {new["host_id"]}
    assert installation.app_servers.kept[-1] == new["host_id"]
    assert await greet(installation) == {"greeting": "Hi Ada"}
    assert "no schedule applies" in caplog.text
    assert f"did not delete the host {old['host_id']}" in caplog.text


async def test_a_cancel_after_the_move_keeps_the_file_that_the_new_app_server_runs(
    installation, folder, monkeypatch
):
    text = GREET.replace("Hello", "Hi")

    async def cancel(api) -> int:
        raise asyncio.CancelledError

    with monkeypatch.context() as broken, pytest.raises(asyncio.CancelledError):
        broken.setattr(install, "_update_web_after_switch", cancel)
        await change_file(installation.web, folder / "greet.yaml", text)

    assert (folder / "greet.yaml").read_text() == text
    assert await greet(installation) == {"greeting": "Hi Ada"}


async def test_a_run_of_a_file_goes_on_in_an_app_server_of_another_release(
    installation, client, monkeypatch
):
    run_id = await start(installation.engine, "confirm-a-guest", person="Bo")
    await wait_for(installation.engine, run_id, RunState.PARKED)

    with monkeypatch.context() as later:
        # As after an install or a removal of a Python package.
        later.setattr(packages, "get_release_name", lambda wheels: "another-release")
        await install.install(installation.web)
        await answer(client, run_id)
        run = await wait_for(installation.engine, run_id, RunState.FINISHED, RunState.FAILED)
    await install.install(installation.web)

    assert await read_output(run) == {"greeting": "Confirmed Bo"}, run.failure


async def test_the_first_move_that_fails_gives_its_own_error(installation, monkeypatch):
    def fail(manifests) -> None:
        raise RuntimeError("no watcher declares")

    client = connected_app_server.client
    manifest = connected_app_server.declaration.manifest
    connected_app_server.remove_declared(installation.web)
    monkeypatch.setattr(connected_app_server, "client", None)
    monkeypatch.setattr(connection, "declare_watchers", fail)
    try:
        with pytest.raises(RuntimeError, match="no watcher declares"):
            switch_to_app_server(
                installation.web,
                read_app_server(installation.settings),
                manifest,
                {},
                PackageRecord.read(installation.settings.data_dir),
            )
        assert not connected_app_server.client
    finally:
        monkeypatch.undo()
        connected_app_server.client = client
        switch_to_app_server(
            installation.web,
            read_app_server(installation.settings),
            manifest,
            {},
            PackageRecord.read(installation.settings.data_dir),
        )
    assert await greet(installation) == {"greeting": "Hello Ada"}


async def test_after_a_start_web_keeps_the_app_server_that_serves_the_folder(installation, folder):
    app_server = read_app_server(installation.settings)

    await install.ensure_app_server(installation.web)

    assert read_app_server(installation.settings) == app_server

    # web did not reach the app server at its start, and the app server runs.
    connected_app_server.remove_declared(installation.web)
    assert not get_workflow("greet-a-guest")
    await install.ensure_app_server(installation.web)

    assert read_app_server(installation.settings) == app_server
    assert await greet(installation) == {"greeting": "Hello Ada"}


async def test_after_a_start_web_replaces_an_app_server_that_does_not_serve_the_folder(
    installation, folder
):
    first = read_app_server(installation.settings)
    (folder / "greet.yaml").write_text(GREET.replace("Hello", "Welcome"))

    await install.ensure_app_server(installation.web)

    second = read_app_server(installation.settings)
    assert second["app_server_id"] != first["app_server_id"]
    assert await greet(installation) == {"greeting": "Welcome Ada"}

    installation.app_servers.processes[second["host_id"]].kill()
    installation.app_servers.processes[second["host_id"]].wait(timeout=30)
    await install.ensure_app_server(installation.web)

    third = read_app_server(installation.settings)
    assert third["app_server_id"] != second["app_server_id"]
    assert await greet(installation) == {"greeting": "Welcome Ada"}
    assert set(installation.app_servers.processes) == {third["host_id"]}


async def test_web_takes_an_app_server_of_another_protocol_as_gone(installation, monkeypatch):
    # The new web of an upgrade meets the app server of before, which it then replaces.
    monkeypatch.setattr(signature, "PROTOCOL", "another")

    with pytest.raises(AppServerDownError):
        read_app_server_manifest(installation.settings, read_app_server(installation.settings))
    with pytest.raises(FatalError):
        await connected_app_server.client.get_health()


async def test_after_a_start_web_replaces_an_app_server_of_another_image(installation):
    first = read_app_server(installation.settings)
    # As after an upgrade on the channel main: another image with the same version of Druks.
    settings = installation.settings.model_copy(update={"app_server_image": "a newer image"})
    configure_settings(settings)
    try:
        await install.ensure_app_server(installation.web)
        second = read_app_server(settings)
        await install.ensure_app_server(installation.web)
        third = read_app_server(settings)
    finally:
        configure_settings(installation.settings)

    assert (second["image"], second["release"]) == ("a newer image", first["release"])
    assert second["app_server_id"] != first["app_server_id"]
    assert third == second
    assert await greet(installation) == {"greeting": "Hello Ada"}


async def test_a_start_of_web_runs_no_change_with_a_finding(
    installation, folder, apps_engine, caplog
):
    app_server = read_app_server(installation.settings)
    (folder / "jotter.yaml").write_text(JOTTER.replace(", key: true", ""))

    await install.ensure_app_server(installation.web)

    assert "run `druks apps install --confirm`" in caplog.text
    assert inspect(apps_engine).get_unique_constraints("jotter_jot")
    assert read_app_server(installation.settings) == app_server
    assert await greet(installation) == {"greeting": "Hello Ada"}


async def test_a_confirmed_install_still_needs_squawk(
    installation, folder, apps_engine, monkeypatch
):
    (folder / "jotter.yaml").write_text(JOTTER.replace(", key: true", ""))

    with monkeypatch.context() as gone:
        gone.setattr(constants, "SQUAWK", ("no-such-squawk",))
        with pytest.raises(InstallError, match="does not start"):
            await install.install(installation.web, is_risk_confirmed=True)

    assert inspect(apps_engine).get_unique_constraints("jotter_jot")


async def test_at_its_start_web_asks_the_app_server_what_it_declares(installation):
    app_server = read_app_server(installation.settings)

    manifest = read_app_server_manifest(installation.settings, app_server)

    assert [workflow["kind"] for workflow in manifest["workflows"]] == [
        "confirm-a-guest",
        "greet-a-guest",
    ]
    nobody = app_server | {"url": f"http://127.0.0.1:{get_free_port()}"}
    with pytest.raises(AppServerDownError, match="ConnectError"):
        read_app_server_manifest(installation.settings, nobody)
    # An answer that the secret of the app server did not sign is not the answer of the app server.
    stranger = HTTPServer(("127.0.0.1", 0), Stranger)
    threading.Thread(target=stranger.serve_forever, daemon=True).start()
    try:
        unsigned = app_server | {"url": f"http://127.0.0.1:{stranger.server_port}"}
        with pytest.raises(
            AppServerDownError, match="HTTP 200 with no signature of the app server"
        ):
            read_app_server_manifest(installation.settings, unsigned)
    finally:
        stranger.shutdown()
        stranger.server_close()


async def test_before_web_has_its_app_server_a_run_answers_that_druks_starts_its_apps(
    installation, client
):
    run_id = await start(installation.engine, "confirm-a-guest", person="Eve")
    await wait_for(installation.engine, run_id, RunState.PARKED)
    manifest = connected_app_server.declaration.manifest

    connected_app_server.remove_declared(installation.web)
    waiting = await client.post(f"/api/runs/{run_id}/resume", json={"control": "continue"})
    assert (waiting.status_code, waiting.json()["detail"]) == (503, STARTING)
    assert waiting.headers["retry-after"] == "5"

    switch_to_app_server(
        installation.web,
        read_app_server(installation.settings),
        manifest,
        {},
        PackageRecord.read(installation.settings.data_dir),
    )
    await answer(client, run_id)
    finished = await wait_for(installation.engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert await read_output(finished) == {"greeting": "Confirmed Eve"}, finished.failure


async def test_a_run_waits_for_the_app_server_that_declares_its_workflow(installation, monkeypatch):
    engine = installation.engine
    declared = get_workflow("greet-a-guest")
    run_id = await start(engine, "greet-a-guest", person="Flo")
    workflow_registry.remove(declared)
    try:
        await asyncio.sleep(1)
        async with get_session(engine) as session:
            assert (await session.get(Run, run_id)).state == RunState.RUNNING
    finally:
        workflow_registry.register(declared)

    finished = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert await read_output(finished) == {"greeting": "Hello Flo"}, finished.failure

    # An app server that never declares the workflow ends the run with the reason.
    monkeypatch.setattr(workflows, "_WORKFLOW_WAIT_SECONDS", 0)
    run_id = await start(engine, "greet-a-guest", person="Gus")
    workflow_registry.remove(declared)
    try:
        lost = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    finally:
        workflow_registry.register(declared)
    assert lost.state == RunState.FAILED
    assert "Druks has no workflow greet-a-guest." in lost.failure


async def test_the_route_of_the_command_takes_only_its_bearer(installation, client, monkeypatch):
    calls = []

    async def run_install(api, **options):
        calls.append(options)
        if len(calls) == 2:
            raise InstallError("The new app server did not answer.")
        return {"apps": ["jotter"]}

    monkeypatch.setattr(install, "install", run_install)
    token = secrets.get_install_token(installation.settings)

    for headers in ({}, {"Authorization": "Bearer wrong"}):
        refused = await client.post("/api/app-server/install", headers=headers)
        assert refused.status_code == 403
    assert not calls

    done = await client.post(
        "/api/app-server/install", headers={"Authorization": f"Bearer {token}"}
    )
    assert (done.status_code, done.json()) == (200, {"apps": ["jotter"]})
    failed = await client.post(
        "/api/app-server/install",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "confirm": True,
            "repository": "https://git.example/guests",
            "commit": "c0",
            "token": "key",
            "remove": "acme-old",
        },
    )
    assert calls == [
        {
            "is_risk_confirmed": False,
            "repository": "",
            "commit": "",
            "token": "",
            "removed_package": "",
        },
        {
            "is_risk_confirmed": True,
            "repository": "https://git.example/guests",
            "commit": "c0",
            "token": "key",
            "removed_package": "acme-old",
        },
    ]
    assert (failed.status_code, failed.json()["detail"]) == (
        422,
        "The new app server did not answer.",
    )


async def test_dbos_knows_the_kind_of_a_live_run_before_an_app_server_declares_it(installation):
    workflows.register_live_kinds(["a-guest-of-later", "greet-a-guest"])

    known = _get_or_create_dbos_registry().workflow_info_map
    assert "a-guest-of-later" in known
    # The kind of a class that web has keeps the workflow of that class.
    assert workflows._entries["greet-a-guest"] is get_workflow("greet-a-guest")._entry


async def test_a_tick_waits_for_the_app_server_that_declares_its_workflow(
    installation, monkeypatch
):
    engine = installation.engine
    fired = []

    async def fire(cls, context) -> None:
        fired.append(cls)

    monkeypatch.setattr(workflows, "_run_scheduled_instance", fire)
    options = {"queue_name": TASK_QUEUE, "workflow_name": "sweep-of-later.scheduled"}
    handle = await get_dbos_client().enqueue_async(options, datetime.now(UTC), None)
    async with session_scope(engine) as session:
        kinds = await Run.list_live_ticks(session)
    assert kinds == ["sweep-of-later"]

    # As a start of web, which finds the tick of the web of before.
    shutdown()
    init_dbos()
    workflows.register_live_ticks(kinds)
    await launch()
    await asyncio.sleep(1)
    assert not fired

    later = SimpleNamespace(kind="sweep-of-later", dispatch=None)
    monkeypatch.setitem(workflow_registry._items, later.kind, later)
    await handle.get_result()
    assert fired == [later]


async def test_web_with_no_app_server_files_no_schedule_for_it():
    names = {name for name, _, _ in durable_engine._task_schedules}

    assert not server.settings.app_server_image
    assert "core.reap_deleted_files.scheduled" in names
    assert not names & {
        "core.do_remaining_actions.scheduled",
        "core.reap_webhook_receipts.scheduled",
    }


async def test_before_web_has_its_app_server_an_unknown_path_answers_that_druks_starts_its_apps(
    monkeypatch,
):
    monkeypatch.setattr(server, "is_waiting_for_app_server", lambda: True)
    with pytest.raises(HTTPException) as starting:
        await server.api_not_found("jotter/pages")
    assert (starting.value.status_code, starting.value.detail) == (503, STARTING)


async def poll_orders(installation) -> Run:
    """Fire one tick of the watcher of the orders, and give its run once it ended."""
    tick_id = await trigger_schedule("acme-new-orders")
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    [run_id] = [
        step["child_workflow_id"]
        for step in await DBOS.list_workflow_steps_async(tick_id, load_output=False)
        if step["child_workflow_id"]
    ]
    return await wait_for(installation.engine, run_id, RunState.FINISHED, RunState.FAILED)


async def test_an_install_puts_a_service_file_and_its_watcher_in_place_with_no_restart(
    installation, folder, monkeypatch
):
    engine = installation.engine
    requests = []
    answers = [
        httpx.Response(200, json={"cursor": "c1", "orders": [{"order_id": "o-7"}]}),
        httpx.Response(200, json={"cursor": "c2", "orders": []}),
    ]
    send = httpx.AsyncHTTPTransport.handle_async_request

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return answers.pop(0)

    async def handle_async_request(self, request):
        if request.url.host != "orders.acme.example":
            return await send(self, request)
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    (folder / "acme-orders.yaml").write_text(ORDERS_SERVICE)
    (folder / "acme-new-orders.yaml").write_text(ORDERS_WATCHER)
    (folder / "note-new-orders.yaml").write_text(NOTE_ORDERS)

    await install.install(installation.web)
    async with session_scope(engine):
        await connect_service("acme_orders", identity={}, secrets={"api_key": "ord-key"})

    # The code of the watcher runs in the app server, and web calls the API with the key of the
    # card.
    first = await poll_orders(installation)
    assert first.state == RunState.FINISHED, first.failure
    assert requests[0].headers["X-Api-Key"] == "ord-key"
    async with asyncio.timeout(30):
        while True:
            async with get_session(engine) as session:
                noted = await session.scalar(select(Run).where(Run.kind == "note-new-orders"))
            if noted and noted.state == RunState.FINISHED:
                break
            await asyncio.sleep(0.05)
    assert await read_output(noted) == {"note": "Order o-7"}

    # The class of a changed Service file takes the place of the one that web holds.
    (folder / "acme-orders.yaml").write_text(ORDERS_SERVICE.replace("X-Api-Key", "X-Acme-Key"))
    await install.install(installation.web)
    second = await poll_orders(installation)
    assert second.state == RunState.FINISHED, second.failure
    assert requests[1].headers["X-Acme-Key"] == "ord-key"
    assert "X-Api-Key" not in requests[1].headers
    assert str(requests[1].url) == "https://orders.acme.example/orders?after=c1"

    # With no file that takes its event, the watcher runs no more.
    (folder / "note-new-orders.yaml").unlink()
    await install.install(installation.web)
    assert not get_workflow("acme-new-orders")

    # With no file, the service has no card.
    (folder / "acme-new-orders.yaml").unlink()
    (folder / "acme-orders.yaml").unlink()
    await install.install(installation.web)
    assert "acme_orders" not in service_registry


GUESTS = """\
apiVersion: druks/v1
kind: App
name: guests
description: Greets the guests.
python: acme_guests
"""


async def test_an_install_takes_the_python_package_of_an_app_from_a_repository(
    installation, client, admin, folder, tmp_path, monkeypatch
):
    monkeypatch.setattr(installation.app_servers, "has_own_python", True)
    data_dir = installation.settings.data_dir
    repository = tmp_path / "guests"
    address = f"file://{repository}"
    first = commit_package(repository, "Hello")
    (folder / "guests.yaml").write_text(GUESTS)

    async def read_greeting() -> object:
        return (await client.get("/api/guests/greeting")).json()

    done = await install.install(installation.web, repository=address, commit=first)

    assert done["packages"] == [{"name": "acme-guests", "repository": address, "commit": first}]
    assert await read_greeting() == "Hello"
    _, problems = await asyncio.to_thread(read_folder)
    assert not problems
    # The check of the Workflows page knows the package too, which only the app server installs.
    checked = await client.post(
        "/api/workflows/files/check", json={"text": GREET, "file": "greet.yaml"}, headers=admin
    )
    assert checked.json()["problems"] == []

    # A new app server, here for one that is gone, installs the saved wheel and needs no repository.
    repository.rename(tmp_path / "away")
    app_server = read_app_server(installation.settings)
    installation.app_servers.processes[app_server["host_id"]].kill()
    installation.app_servers.processes[app_server["host_id"]].wait(timeout=30)
    await install.ensure_app_server(installation.web)
    again = read_app_server(installation.settings)
    assert (again["app_server_id"] != app_server["app_server_id"], again["release"]) == (
        True,
        app_server["release"],
    )
    assert await read_greeting() == "Hello"
    (tmp_path / "away").rename(repository)

    second = commit_package(repository, "Welcome")
    await install.install(installation.web, repository=address, commit=second)

    assert await read_greeting() == "Welcome"
    changed = read_app_server(installation.settings)
    assert changed["release"] != app_server["release"]
    # The start of web reads the same release, so it keeps the app server.
    await install.ensure_app_server(installation.web)
    assert read_app_server(installation.settings) == changed
    [wheel] = [path for path in (data_dir / constants.PACKAGES_FOLDER).iterdir() if path.is_dir()]
    record = PackageRecord.read(data_dir)
    assert list(record.wheels) == [wheel.name]

    # Druks keeps the versions of its own dependencies.
    unfit = commit_package(repository, "Hi", dependencies=["pydantic<2"])
    with pytest.raises(InstallError, match="pydantic<2"):
        await install.install(installation.web, repository=address, commit=unfit)
    with pytest.raises(ManifestError, match="'acme_guests' names no installed package"):
        await install.install(installation.web, removed_package="acme_guests")
    assert await read_greeting() == "Welcome"
    assert vars(PackageRecord.read(data_dir)) == vars(record)

    (folder / "guests.yaml").unlink()
    removed = await install.install(installation.web, removed_package="acme_guests")

    assert (removed["apps"], removed["packages"]) == (["jotter"], [])
    assert not PackageRecord.read(data_dir).wheels


GUEST_WORKFLOWS = """\
from druks.workflows import Workflow, YesNo


class {name}(Workflow):
    async def run_multistep(self) -> str:
        await YesNo.wait(input_request={{"presentation": "in_app", "label": "Invite Ada?"}})
        return {answer!r}
"""


@pytest.mark.timeout(400)
async def test_a_question_from_before_a_new_version_says_that_the_app_changed(
    installation, client, folder, tmp_path, monkeypatch
):
    monkeypatch.setattr(installation.app_servers, "has_own_python", True)
    engine = installation.engine
    repository = tmp_path / "guests"

    async def install_version(name: str, answer: str) -> dict:
        files = {
            "__init__.py": "",
            "workflows.py": GUEST_WORKFLOWS.format(name=name, answer=answer),
        }
        commit = commit_files(repository, "acme_guests", files)
        address = f"file://{repository}"
        return await install.install(installation.web, repository=address, commit=commit)

    async def ask() -> str:
        run_id = await start(engine, "guests.invite")
        run = await wait_for(engine, run_id, RunState.PARKED, RunState.FAILED)
        assert run.state == RunState.PARKED, run.failure
        return run_id

    async def read_gate(run_id: str) -> dict:
        return (await client.get(f"/api/gates/{run_id}")).json()

    async def read_changed(run_id: str) -> str | None:
        [listed] = [
            item
            for item in (await client.get("/api/inbox/needs-you")).json()
            if item.get("run") == run_id
        ]
        return listed["appChangedAt"]

    (folder / "guests.yaml").write_text(GUESTS)
    first = await install_version("Invite", "old code")
    assert first["waiting_runs"] == []
    old = await ask()

    # Druks builds the same commit again in a new app server, as after an upgrade.
    again = await install.install(installation.web)
    assert again["waiting_runs"] == []
    assert "app_changed_at" not in (await read_gate(old))["ask"]
    assert not await read_changed(old)

    done = await install_version("Invite", "new code")

    assert done["waiting_runs"] == [
        {
            "run": old,
            "workflow": "guests.invite",
            "question": "Invite Ada?",
            "note": constants.RUN_GOES_ON,
        }
    ]
    gate = await read_gate(old)
    assert gate["ask"]["app_changed_at"]
    assert await read_changed(old)
    new = await ask()
    assert "app_changed_at" not in (await read_gate(new))["ask"]
    async with asyncio.timeout(30):
        while True:
            async with get_session(engine) as session:
                [message] = await session.scalars(
                    select(Notification).where(Notification.run_id == old)
                )
            if message.body.startswith("The app changed since this question."):
                break
            await asyncio.sleep(0.1)

    # An answer to the question as it was before gets a refusal, and the next one goes in.
    body = {"parkedAt": gate["parkedAt"], "control": "yes"}
    stale = await client.post(f"/api/gates/{old}/answer", json=body)
    assert (stale.status_code, stale.json()["code"]) == (409, "GATE_APP_CHANGED")
    body["appChangedAt"] = gate["ask"]["app_changed_at"]
    taken = await client.post(f"/api/gates/{old}/answer", json=body)
    assert taken.status_code == 200, taken.text
    run = await wait_for(engine, old, RunState.FINISHED, RunState.FAILED)
    assert await read_output(run) == "new code", run.failure

    gone = await install_version("Greet", "other code")

    assert [(run["run"], run["note"]) for run in gone["waiting_runs"]] == [
        (new, constants.RUN_CANNOT_GO_ON)
    ]
    async with get_session(engine) as session:
        await (await session.get(Run, new)).cancel(failure="The workflow is gone.")
        await session.commit()
    (folder / "guests.yaml").unlink()
    await install.install(installation.web, removed_package="acme_guests")


LEDGER = {
    "__init__.py": "",
    "app.py": """\
from druks.apps import App, AppSettings


class Ledger(App):
    name = "ledger"

    class Settings(AppSettings):
        page_size: int = 20
""",
    "models.py": """\
from druks.db import Model
from druks.db.fields import EncryptedTextField, Secret
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column


class Book(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    owner: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    token: Mapped[Secret] = EncryptedTextField(default="")


class Entry(Model):
    code: Mapped[str] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("ledger_book.id"))
""",
    "routes.py": """\
from druks.accounts import Account, current_account
from fastapi import APIRouter, Depends

from acme_ledger.models import Book, Entry

router = APIRouter(prefix="/books")


@router.get("")
async def list_books() -> list[dict]:
    return [
        {"id": book.id, "token": book.token.decrypt(), "entries": len(entries)}
        for book in await Book.all()
        for entries in [await Entry.filter(book_id=book.id)]
    ]


@router.post("")
async def add_book(account: Account = Depends(current_account)) -> int:
    return (await Book.create(owner=account.id, token="new")).id
""",
    "dist/entry.js": "export default 1;",
    "migrations/versions/ledger_0001.py": """\
import sqlalchemy as sa
from alembic import op

revision = "ledger_0001"
down_revision = None


def upgrade():
    op.create_table(
        "ledger_book",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner", sa.String(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("token", sa.LargeBinary(), nullable=False),
        sa.Column("writes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_id", sa.Integer(), sa.Computed("id + 1", persisted=True)),
    )
    op.create_table(
        "ledger_entry",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("ledger_book.id"), nullable=False),
    )
    op.create_table("ledger_kind", sa.Column("name", sa.String(), primary_key=True))
    op.execute("INSERT INTO ledger_kind VALUES ('a; 100%')")
    op.execute(
        "CREATE FUNCTION ledger_count() RETURNS trigger LANGUAGE plpgsql AS "
        "'BEGIN NEW.writes = NEW.writes + 1; RETURN NEW; END'"
    )
    op.execute(
        "CREATE TRIGGER ledger_count BEFORE INSERT OR UPDATE ON ledger_book "
        "FOR EACH ROW EXECUTE FUNCTION ledger_count()"
    )
    op.execute("commit;")
""",
}


def make_migration(number: int, body: str) -> dict[str, str]:
    name = f"ledger_{number:04d}"
    lines = [
        "import sqlalchemy as sa",
        "from alembic import op",
        f"revision = {name!r}",
        f"down_revision = 'ledger_{number - 1:04d}'",
        "def upgrade():",
        f"    {body}",
    ]
    return {f"migrations/versions/{name}.py": "\n".join(lines) + "\n"}


# Six installs with a real pip take most of the usual limit on a busy machine.
@pytest.mark.timeout(400)
async def test_an_install_moves_the_tables_of_a_python_app_and_runs_its_migrations(
    installation, client, folder, tmp_path, monkeypatch, apps_engine
):
    monkeypatch.setattr(installation.app_servers, "has_own_python", True)
    repository = tmp_path / "ledger"
    files = dict(LEDGER)

    def commit(**changes: str) -> dict[str, str]:
        files.update(changes)
        entry = "[druks.apps]\nledger = acme_ledger.app:Ledger\n"
        made = commit_files(repository, "acme_ledger", files, entry_points=entry)
        return {"repository": f"file://{repository}", "commit": made}

    first = commit()
    # The app ran in web before, at its first revision.
    history = Config(str(_ALEMBIC_INI))
    history.set_main_option(
        "version_locations", str(repository / "acme_ledger" / "migrations" / "versions")
    )
    history.set_main_option("sqlalchemy.url", URL)
    history.attributes["version_table"] = "alembic_version_ledger"
    await asyncio.to_thread(command.upgrade, history, "head")
    async with installation.engine.begin() as core:
        owner = await core.scalar(text("SELECT id FROM accounts LIMIT 1"))
        sealed = encrypt(b"of core", "ledger_book.token")
        add = text("INSERT INTO ledger_book (owner, token) VALUES (:owner, :token)")
        await core.execute(add, [{"owner": owner, "token": token} for token in (sealed, b"")])
        await core.execute(text("DELETE FROM ledger_book WHERE id = 2"))
        await core.execute(text("INSERT INTO ledger_entry VALUES ('one', 1), ('two', 1)"))

    second = commit(
        **make_migration(
            2, "op.execute(\"INSERT INTO ledger_kind\\nSELECT 'b' WHERE 'a' LIKE '%a'\")"
        )
    )
    done = await install.install(installation.web, **second)

    assert (done["apps"], done["table_backups"]) == (["jotter", "ledger"], [])
    books = "/api/ledger/books"
    assert (await client.get(books)).json() == [{"id": 1, "token": "of core", "entries": 2}]
    # The next id is the one that it would be in core.
    assert (await client.post(books)).json() == 3
    assert (await client.get("/app/ledger/entry.js")).text == "export default 1;"
    listed = {app["name"]: app for app in (await client.get("/api/apps")).json()}
    assert listed["ledger"]["hasFrontend"]

    # A command of druks has no code of the app. It asks the app server.
    config = tmp_path / "druks.toml"
    config.write_text("[apps.field_notes]\nenabled = false\n\n[apps.ledger]\nenabled = true\n")
    settings = installation.settings
    doctor = await asyncio.create_subprocess_exec(
        *(sys.executable, "-m", "druks.cli", "doctor"),
        env=os.environ
        | {
            "DRUKS_CONFIG": str(config),
            "DRUKS_DATA_DIR": str(settings.data_dir),
            "DRUKS_DATABASE_URL": URL,
            "DRUKS_APPS_DATABASE_URL": settings.apps_database_url.get_secret_value(),
            "DRUKS_APP_SERVER_IMAGE": settings.app_server_image,
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    report, _ = await doctor.communicate()
    assert re.search(r"✓  ledger:settings +coherent", report.decode()), report.decode()

    def read_kinds() -> list[str]:
        with apps_engine.connect() as connection:
            return sorted(connection.scalars(text("SELECT name FROM ledger_kind")))

    assert read_kinds() == ["a; 100%", "b"]
    with apps_engine.connect() as connection:
        # The trigger of the app ran in core, and not again for the move.
        writes = connection.execute(text("SELECT writes, next_id FROM ledger_book ORDER BY id"))
        assert writes.all() == [(1, 2), (1, 4)]
    async with installation.engine.connect() as core:
        assert await core.scalar(text("SELECT token FROM ledger_book")) == sealed
    with apps_engine.connect() as connection:
        rights = "SELECT has_table_privilege(:login, 'alembic_version_ledger', :right)"
        login = get_app_server_login_name(apps_engine.url.database)
        assert [
            connection.scalar(text(rights), {"login": login, "right": right})
            for right in ("SELECT", "UPDATE")
        ] == [True, False]

    third = commit(
        **make_migration(3, "op.execute('ALTER TABLE ledger_kind\\nRENAME name TO title')")
    )
    with pytest.raises(InstallError, match="RENAME name TO title: renaming-column"):
        await install.install(installation.web, **third)
    assert read_kinds() == ["a; 100%", "b"]

    def fail(manifests) -> None:
        raise RuntimeError("no switch")

    with monkeypatch.context() as broken, pytest.raises(RuntimeError, match="no switch"):
        broken.setattr("druks.app_server.install.connection.declare_watchers", fail)
        await install.install(installation.web, is_risk_confirmed=True, **third)
    # The tables go back too, so the app server of before still fits them.
    assert read_kinds() == ["a; 100%", "b"]
    assert len((await client.get(books)).json()) == 2

    changed = await install.install(installation.web, is_risk_confirmed=True, **third)

    backups = [name.split("_2")[0] for name in changed["table_backups"]]
    assert backups == [
        "druks_backup.ledger_book",
        "druks_backup.ledger_entry",
        "druks_backup.ledger_kind",
    ]
    # The migrations ran, so the same commit again changes no table.
    again = await install.install(installation.web, **third)
    assert (again["table_changes"], again["table_backups"]) == ([], [])

    with pytest.raises(InstallError, match="ledger do not fit its tables.*ledger_0003"):
        await install.install(installation.web, **first)
    reads = commit(**make_migration(4, "op.get_bind().execute(sa.text('SELECT 1')).all()"))
    with pytest.raises(InstallError, match="ledger cannot become SQL"):
        await install.install(installation.web, **reads)
    # The database would refuse this, because no value has the name.
    unnamed = commit(
        **make_migration(4, "op.execute('UPDATE ledger_kind SET title = $${\"a\":true}$$')")
    )
    with pytest.raises(InstallError, match="names the value :true and gives none"):
        await install.install(installation.web, **unnamed)
    assert len((await client.get(books)).json()) == 2

    # A restart of web finds the app server that runs.
    manifest = connected_app_server.declaration.manifest
    connected_app_server.remove_declared(installation.web)
    assert (await client.get("/app/ledger/entry.js")).status_code == 404
    app_server = read_app_server(settings)
    connect_running_app_server(installation.web, settings, app_server, manifest)
    assert (await client.get("/app/ledger/entry.js")).status_code == 200

    with monkeypatch.context() as named:
        named.setitem(settings.apps, "ledger", {})
        with pytest.raises(InstallError, match=r"Remove \[apps.ledger\]"):
            await install.install(installation.web, removed_package="acme_ledger")
    removed = await install.install(installation.web, removed_package="acme_ledger")

    assert removed["apps"] == ["jotter"]
    assert (await client.get("/app/ledger/entry.js")).status_code == 404
    assert "ledger_book" in inspect(apps_engine).get_table_names()
