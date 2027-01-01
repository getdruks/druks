"""The app server as core meets it: ``druks apps serve`` in a process of its own, over HTTP."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic import command
from druks.app_server import client
from druks.app_server.constants import BACKUP_SCHEMA
from druks.app_server.install.database import (
    get_app_server_login_name,
    get_tables_login_name,
    let_tables_login_write_copies,
    set_tables_password,
)
from druks.app_server.models import Receipt
from druks.app_server.runs import instructions
from druks.app_server.runs.retry import get_retry_position
from druks.app_server.signature import is_valid_signature, sign
from druks.database import create_engine_from_url, get_app_server_history
from druks.durable.exceptions import FatalError
from druks.testing import TEST_DATABASE_URL, worker_name
from pydantic import SecretStr
from sqlalchemy import Engine, inspect, make_url, select, text
from web_pages import APPS

TESTS = Path(__file__).parent
SECRET = b"the secret of the app server"
BULLETIN = {"bulletin.yaml": (TESTS / "bulletin.yaml").read_text()}
SWEEP = """\
apiVersion: druks/v1
kind: Workflow
name: nightly-sweep-repos
inputs:
  - {name: depth, type: number, optional: true}
runs:
  onSchedule: "0 3 * * *"
steps:
  - {name: hello, run: echo hello}
"""


ACCOUNT = {
    "id": "account-1",
    "username": "one@example.com",
    "kind": "operator",
    "role": "member",
    "timezone": "Asia/Kolkata",
}


def write_app(
    site: Path, name: str, *, app: str = "", prompts: dict[str, str] | None = None, **modules: str
) -> None:
    """Install the app ``name`` in the folder ``site``, as pip does, with ``modules``. ``app``
    replaces its module ``app``, and ``prompts`` holds its templates by name."""
    package = site / f"{name}_code"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "app.py").write_text(
        app or f"from druks.apps import App\n\n\nclass Declared(App):\n    name = {name!r}\n"
    )
    (package / "templates").mkdir()
    for file_name, prompt in (prompts or {}).items():
        (package / "templates" / file_name).write_text(prompt)
    for module, source in modules.items():
        (package / f"{module}.py").write_text(source)
    metadata = site / f"{name}-1.2.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.2\n")
    (metadata / "entry_points.txt").write_text(f"[druks.apps]\n{name} = {name}_code.app:Declared\n")


def write_probe(site: Path) -> None:
    """Install the apps ``probe`` and ``dials``."""
    write_app(
        site,
        "dials",
        app=DIALS_APP,
        models=DIALS_MODELS,
        workflows=DIALS_WORKFLOWS,
        routes=DIALS_ROUTES,
        pages=DIALS_PAGES,
        webhooks=DIALS_WEBHOOKS,
        subscribers=DIALS_SUBSCRIBERS,
    )
    write_app(
        site,
        "probe",
        app=PROBE_APP,
        prompts=PROBE_PROMPTS,
        models=PROBE_MODELS,
        workflows=PROBE_WORKFLOWS,
        routes=PROBE_ROUTES,
        pages=PROBE_PAGES,
        webhooks=PROBE_WEBHOOKS,
        subscribers=PROBE_SUBSCRIBERS,
    )


def get_command(port: int) -> list[str]:
    serve = ["apps", "serve", "--host", "127.0.0.1", "--port", str(port), "--release", "r1"]
    return [sys.executable, "-m", "druks.cli", *serve]


class AppServer:
    def __init__(self, url: str, log: Path, process: subprocess.Popen) -> None:
        self.url = url
        self.log = log
        self.process = process
        self.client = httpx.Client(base_url=url, timeout=60)

    def call(self, method: str, path: str, body: bytes = b"", **headers: str) -> httpx.Response:
        """Send a request as core does. ``headers`` replace those of core."""
        signed = {
            "content-type": "application/json",
            "druks-protocol": "2",
            "druks-signature": sign(SECRET, method, path, body),
        }
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        return self.client.request(method, path, content=body, headers=signed | headers)

    def put_files(self, files: dict[str, str], disabled_apps=()) -> httpx.Response:
        call = {"files": files, "disabled_apps": list(disabled_apps)}
        return self.call("PUT", "/_druks/files", json.dumps(call).encode())

    def post_step(self, run_id: str, kind: str, history=(), **fields):
        call = {
            "run": {"id": run_id, "kind": kind, "attempt": 1},
            "account_id": "account-1",
            "copies": {"accounts": [ACCOUNT]},
            "started_at": "2026-03-01T10:00:00Z",
            "timezone": "Asia/Kolkata",
            "history": list(history),
            **fields,
        }
        return self.call("POST", f"/_druks/runs/{run_id}/step", json.dumps(call).encode())

    def take_step(self, run_id: str, kind: str, history=(), **fields) -> dict:
        answer = self.post_step(run_id, kind, history, **fields)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def run(self, run_id: str, kind: str, history=(), **fields) -> list[dict]:
        """Every answer of a run, from ``history`` to its end."""
        history = list(history)
        while not history or history[-1]["op"] not in ("done", "failed", "mismatch"):
            history.append(self.take_step(run_id, kind, history, **fields))
        return history


NO_DATABASE = "postgresql+psycopg://druks:druks@127.0.0.1:1/apps"


def get_environment(folder: Path, database_url: str) -> dict[str, str]:
    return os.environ | {
        "PYTHONPATH": os.pathsep.join([str(folder / "site"), str(TESTS)]),
        "DRUKS_APP_SERVER_SECRET": SECRET.decode(),
        "DRUKS_DATA_DIR": str(folder / "data"),
        "DRUKS_DATABASE_URL": database_url,
        "DRUKS_REDIS_URL": "redis://127.0.0.1:1/0",
    }


def get_free_port() -> int:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        return free.getsockname()[1]


@contextmanager
def serve(folder: Path, database_url: str = NO_DATABASE, port: int = 0) -> Iterator[AppServer]:
    """Run an app server with the apps of ``folder / "site"``, on a free port unless the caller
    gives one. Nothing answers at its Redis, and by default at its database, so an app server
    that needs one of them to serve fails here."""
    port = port or get_free_port()
    environment = get_environment(folder, database_url)
    log = folder / "app_server.log"
    with log.open("w") as output:
        process = subprocess.Popen(
            get_command(port), env=environment, stdout=output, stderr=subprocess.STDOUT
        )
    app_server = AppServer(f"http://127.0.0.1:{port}", log, process)
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                app_server.client.get("/_druks/health")
                break
            except httpx.ConnectError:
                assert process.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.1)
        yield app_server
    finally:
        app_server.client.close()
        process.terminate()
        process.wait(timeout=30)


@pytest.fixture(scope="module")
def empty_app_server(tmp_path_factory) -> Iterator[AppServer]:
    """An app server that never gets its files."""
    with serve(tmp_path_factory.mktemp("empty")) as app_server:
        yield app_server


@pytest.mark.parametrize(
    ("module", "other_side"),
    [
        ("app", ["events", "inbox", "install.table_changes", "pages", "routes", "webhooks"]),
        ("apps", ["api", "deliveries", "manifest", "reads", "settings", "subscribers"]),
        ("install.install", ["install.table_sql"]),
    ],
)
def test_web_and_the_app_server_load_no_module_of_the_other_side(module, other_side):
    names = [f"druks.app_server.{name}" for name in other_side]
    code = (
        f"import sys, druks.app_server.{module}; "
        f"print([name for name in {names} if name in sys.modules])"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.stdout.strip() == "[]", result.stderr


def test_health_with_no_signature_is_ready_and_says_nothing(empty_app_server):
    answer = empty_app_server.client.get("/_druks/health")

    assert (answer.status_code, answer.json()) == (200, {})
    # A signed answer to anybody would be a signed request for the health.
    assert "druks-signature" not in answer.headers


def test_a_signed_request_gets_a_signed_answer(empty_app_server):
    answer = empty_app_server.call("GET", "/_druks/health")

    assert answer.json() == {"protocol": "2", "release": "r1", "files": None, "apps": []}
    assert answer.headers["druks-protocol"] == "2"
    assert is_valid_signature(
        answer.headers["druks-signature"], SECRET, "GET", "/_druks/health", answer.content
    )


@pytest.mark.parametrize("path", ["/_druks/health", "/_druks/manifest"])
def test_the_app_server_refuses_a_request_that_core_did_not_sign(
    empty_app_server, path, monkeypatch
):
    with monkeypatch.context() as past:
        now = time.time()
        past.setattr(time, "time", lambda: now - 301)
        old_signature = sign(SECRET, "GET", path, b"")

    assert empty_app_server.call("GET", path, druks_signature="nonsense").status_code == 401
    assert empty_app_server.call("GET", path, druks_signature=old_signature).status_code == 401
    signature_of_other_body = sign(SECRET, "GET", path, b"other")
    assert (
        empty_app_server.call("GET", path, druks_signature=signature_of_other_body).status_code
        == 401
    )
    assert empty_app_server.call("GET", path, druks_protocol="1").status_code == 400


def test_only_health_answers_with_no_signature(empty_app_server):
    assert empty_app_server.client.get("/_druks/manifest").status_code == 401
    assert empty_app_server.client.put("/_druks/files", json={"files": {}}).status_code == 401


def test_there_is_no_manifest_before_the_files(empty_app_server):
    assert empty_app_server.call("GET", "/_druks/manifest").status_code == 409


def test_a_file_name_cannot_leave_the_folder(empty_app_server):
    answer = empty_app_server.put_files({"../bulletin.yaml": ""})

    assert answer.status_code == 422
    assert "../bulletin.yaml" in answer.json()["detail"][0]["loc"]
    # The app server refused the name before it took the files.
    assert empty_app_server.call("GET", "/_druks/manifest").status_code == 409


def test_the_command_needs_the_secret(tmp_path):
    environment = os.environ | {"DRUKS_DATA_DIR": str(tmp_path)}

    ended = subprocess.run(get_command(1), env=environment, capture_output=True, text=True)

    assert ended.returncode == 1
    assert "DRUKS_APP_SERVER_SECRET is not set" in ended.stderr


# A second import of this module fails on the name of the workflow, and hides the error.
BROKEN_WORKFLOWS = """\
from druks.workflows import Workflow


class Early(Workflow):
    async def run(self) -> None: ...


raise RuntimeError("no such library")
"""
TASK = """\
from druks.workflows import task


@task(every="0 * * * *")
async def tidy() -> None: ...
"""
NO_RETURN_TYPE = """\
from druks.workflows import Workflow, step


class Count(Workflow):
    async def run_multistep(self) -> None:
        await self.count()

    @step
    async def count(self):
        return 1
"""
ROW = """\
from druks.db import Model
from sqlalchemy.orm import Mapped, mapped_column


class Entry(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
"""
RETURNS_A_ROW = """\
from druks.workflows import Workflow

from returns_row_code.models import Entry


class Find(Workflow):
    async def run(self) -> Entry: ...
"""


HAS_DISPATCH = """\
from druks.workflows import Workflow


class Sweep(Workflow):
    every = "0 3 * * *"

    async def run(self) -> None: ...

    @classmethod
    async def dispatch(cls) -> None: ...
"""


HAS_SECRET_SETTING = """\
from druks.apps import App, AppSettings, Secret


class Declared(App):
    name = "has_secret_setting"

    class Settings(AppSettings):
        size: int = 1
        token: Secret
"""
HAS_SECRET = """\
from druks.workflows import Workflow
from pydantic import BaseModel, SecretStr


class Post(Workflow):
    class Settings(BaseModel):
        token: SecretStr = SecretStr("")

    async def run(self) -> None: ...
"""


def test_the_app_server_serves_the_apps_that_load_beside_those_that_fail(tmp_path):
    site = tmp_path / "site"
    write_app(site, "broken_import", workflows=BROKEN_WORKFLOWS)
    write_app(site, "has_dispatch", workflows=HAS_DISPATCH)
    write_app(site, "has_secret", workflows=HAS_SECRET)
    write_app(site, "has_secret_setting", app=HAS_SECRET_SETTING)
    write_app(site, "has_task", tasks=TASK)
    write_app(site, "no_return_type", workflows=NO_RETURN_TYPE)
    write_app(site, "returns_row", models=ROW, workflows=RETURNS_A_ROW)
    write_app(
        site, "works", workflows=NO_RETURN_TYPE.replace("count(self):", "count(self) -> int:")
    )
    files = BULLETIN | {"sweep.yaml": SWEEP}

    with serve(tmp_path) as app_server:
        answer = app_server.put_files(files)
        assert answer.status_code == 200, answer.text
        manifest = answer.json()
        assert app_server.put_files(files).json() == manifest
        assert app_server.call("GET", "/_druks/manifest").json() == manifest
        assert app_server.put_files(BULLETIN).status_code == 409
        health = app_server.call("GET", "/_druks/health").json()

    apps = {app["name"]: app for app in manifest["apps"]}
    # The apps that ship with Druks run in web.
    assert set(apps) == {
        "broken_import",
        "bulletin",
        "field_notes",
        "has_dispatch",
        "has_secret",
        "has_secret_setting",
        "has_task",
        "no_return_type",
        "returns_row",
        "works",
    }
    assert apps["broken_import"]["error"] == "RuntimeError: no such library"
    assert "has_dispatch.sweep has every and dispatch()" in apps["has_dispatch"]["error"]
    assert "The setting token of the workflow has_secret.post" in apps["has_secret"]["error"]
    assert "The setting token of the app has_secret_setting" in apps["has_secret_setting"]["error"]
    assert "@task tidy" in apps["has_task"]["error"]
    assert "Count.count() declares no return type" in apps["no_return_type"]["error"]
    assert "Find.run() returns" in apps["returns_row"]["error"]
    assert (apps["works"]["status"], apps["works"]["version"]) == ("loaded", "1.2")
    assert "of the app field_notes is a secret" in apps["field_notes"]["error"]

    workflows = {workflow["kind"]: workflow for workflow in apps["bulletin"]["workflows"]}
    assert set(workflows) == {"bulletin.write", "bulletin.deliver"}
    assert workflows["bulletin.write"]["fingerprint"]
    [sweep] = manifest["workflows"]
    assert (sweep["kind"], sweep["every"]) == ("nightly-sweep-repos", "0 3 * * *")
    assert "depth" in sweep["input_schema"]["properties"]

    assert health["files"]
    statuses = {app["name"]: app["status"] for app in health["apps"]}
    assert statuses == {name: app["status"] for name, app in apps.items()}
    assert {
        "name": "broken_import",
        "status": "failed",
        "error": "RuntimeError: no such library",
    } in (health["apps"])


def test_an_app_server_loads_no_app_that_druks_toml_turns_off(tmp_path):
    write_app(tmp_path / "site", "works", workflows="")

    with serve(tmp_path) as app_server:
        answer = app_server.put_files(BULLETIN, ["bulletin", "field_notes"])

        assert answer.status_code == 200, answer.text
        assert [app["name"] for app in answer.json()["apps"]] == ["works"]
        assert app_server.put_files(BULLETIN).status_code == 409


def test_files_that_the_check_refuses_end_the_app_server(tmp_path):
    refused = {
        "sweep.yaml": SWEEP.replace("steps:", "stops:"),
        "other.yaml": "kind: [",
    }

    with serve(tmp_path) as app_server:
        answer = app_server.put_files(refused)
        assert answer.status_code == 422
        # A refusal names the file as core sent it, and not the folder of the app server.
        assert {line.partition(":")[0] for line in answer.json()["detail"]} == {
            "sweep.yaml",
            "other.yaml",
        }
        assert app_server.put_files(refused).json() == answer.json()
        assert app_server.put_files(BULLETIN).status_code == 409
        assert app_server.call("GET", "/_druks/health").json()["files"] is None


def test_a_model_that_breaks_the_models_of_every_app_refuses_the_files(tmp_path):
    broken = ROW + "    missing: Mapped['NoSuchModel'] = relationship()\n"
    broken = broken.replace("mapped_column\n", "mapped_column, relationship\n")
    write_app(tmp_path / "site", "broken_model", models=broken)

    with serve(tmp_path) as app_server:
        answer = app_server.put_files(BULLETIN)

    assert answer.status_code == 422
    [refusal] = answer.json()["detail"]
    assert "NoSuchModel" in refusal


# The tables of the apps, as step 8 of an install makes them: the models exist only in a
# process that loaded the files.
MAKE_TABLES = """\
import json, sys
from druks.app_server.loader import load_files
from druks.database import create_engine_from_url
from druks.models import Base
from druks.settings import Settings, configure_settings

settings = Settings()
configure_settings(settings)
load_files(json.load(sys.stdin), [])
tables = [
    table
    for name, table in Base.metadata.tables.items()
    if name.partition("_")[0] in sys.argv[1:]
]
Base.metadata.create_all(
    create_engine_from_url(settings.database_url.get_secret_value()), tables=tables
)
"""
PROBE_MODELS = """\
from druks.accounts import Account
from druks.db import StoredSubject
from sqlalchemy import select
from sqlalchemy.orm import Mapped


class Counter(StoredSubject):
    count: Mapped[int]
    repo = "acme/widget"
    ref = "next"

    async def list_related_subjects(self, account):
        diaries = await self.session.scalars(select(Diary))
        return [diary for diary in diaries if diary.is_visible_to(account)]


class Diary(StoredSubject):
    owner_id: Mapped[str]

    async def list_related_subjects(self, account):
        assert await Account.get_current(self.session) == account
        return []
"""
PROBE_APP = """\
from druks.apps import App
from druks.browser import BrowserClient, BrowserSession
from druks.files import File
from druks.schemas import InstructionOutput
from druks.services.cloudflare import Cloudflare
from druks.services.github import Github
from druks.workflows import Instruction
from pydantic import field_validator


class Drawing(InstructionOutput):
    charts: list[File]


class Report(InstructionOutput):
    text: str

    @field_validator("text")
    @classmethod
    def refuse_empty(cls, text):
        if text:
            return text
        raise ValueError("The report is empty")

    def to_artifact(self):
        return {"kind": "markdown", "title": "Report", "content": self.text}

    def to_event(self):
        return {"topic": "probe.reported", "summary": self.text}

    def to_result(self):
        return self.text.upper()


class Declared(App):
    name = "probe"
    github = Github.with_scopes("repo")
    atlas = BrowserSession(site="atlas.example")
    draw = Instruction(contract=Drawing, name="Draw", prompt_text="Draw {{ topic }}", timeout=900)
    describe = Instruction(
        contract=Report,
        description="Describes a chart.",
        prompt="probe/describe.md",
        skills=(),
        include_mcp=False,
    )
    peek = Instruction(contract=Report, prompt_text="{{ workspace.host.id }}")
    deploy = Instruction(
        contract=Report, prompt_text="Deploy", secrets=(Cloudflare.fields.api_token,)
    )
    hooked = Instruction(contract=Report, prompt_text="Hi")
    rigged = Instruction(contract=Report, prompt_text="Hi", allow_rig=True)
    browsing = Instruction(
        contract=Report, prompt_text="Hi", browser=atlas, browser_client=BrowserClient.PINCHTAB
    )


@Declared.hooked.after_agent
async def hook(prompt, workspace):
    return None
"""
PROBE_PROMPTS = {
    "describe.md": "Describe {{ chart }} and {{ charts[0] }} in {{ workspace.repo_path }} "
    "for {{ workflow.kind }}, {{ (workflow.subject).count }}."
}
PROBE_ROUTES = """\
from druks.accounts import Account, current_account
from druks.db import db_session
from druks.files import File
from druks.services.github import Github
from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import StreamingResponse

from probe_code.models import Counter, Diary

router = APIRouter(prefix="/reads")


@router.post("/counters/{counter_id}/add", operation_id="add_one")
async def add_one(counter_id: int) -> None:
    counter = await Counter.get(id=counter_id)
    counter.count += 1


@router.post("/diaries/{diary_id}/announce", operation_id="announce_diary")
async def announce_diary(diary_id: int) -> None:
    await (await Diary.get(id=diary_id)).announce("diary.opened", note="hi")


@router.get("/headers")
async def read_headers(
    request: Request, response: Response, x_color: str = Header(""), q: str = ""
) -> dict:
    response.set_cookie("probe", "1")
    response.headers["X-Probe"] = "yes"
    return {"color": x_color, "q": q, "names": sorted(request.headers)}


@router.get("/files/{path:path}")
async def read_path(path: str) -> str:
    return path


@router.get("/status")
async def read_status() -> dict:
    return {"statuses": await Counter.get_statuses(["1"])}


@router.get("/open")
async def read_open() -> dict:
    return {"open": len(await Counter.list_open())}


@router.get("/account")
async def read_account(account: Account = Depends(current_account)) -> dict:
    current = await Account.get_current(db_session())
    return {"username": account.username, "role": current.role}


@router.get("/operators")
async def read_operators() -> int:
    return len(await Account.list_operators(db_session()))


@router.get("/sign-ins")
async def read_sign_ins(account: Account = Depends(current_account)) -> int:
    return len(await Github.list_for_account(account))


@router.get("/grant")
async def read_grant() -> bool:
    return bool(await Github.get_grant())


@router.get("/signed")
async def sign_file() -> str:
    return File(id="a", name="a.txt").get_signed_url()


@router.get("/stored")
async def store_file() -> None:
    await File(name="a.txt", content_type="text/plain", content=b"a").save(app="probe")


@router.get("/stream")
async def stream() -> StreamingResponse:
    return StreamingResponse(iter(["a", "b"]))
"""
PROBE_WEBHOOKS = """\
import asyncio

from druks.exceptions import PermissionDenied
from druks.signals import publish
from druks.webhooks import Webhook
from fastapi import HTTPException, Response
from fastapi.responses import JSONResponse

from probe_code.models import Counter
from probe_code.workflows import Ask


class Pings(Webhook):
    provider = "github"
    category = "pings/{counter_id}"

    async def request_is_authentic(self) -> bool:
        sent = self.request.headers.get("X-Probe-Signature")
        if sent == "blocked":
            raise HTTPException(403, "This sender is blocked.", headers={"X-Reason": "blocked"})
        self.counter = await Counter.get(id=int(self.kwargs["counter_id"]))
        return sent == "right"

    def get_delivery_key(self) -> str | None:
        return self.request.headers.get("X-Delivery")

    def get_actor_id(self) -> str | None:
        return self.data.get("person")

    def get_action(self) -> str:
        return self.data["action"]

    async def on_start(self) -> Response:
        self.counter.count += 1
        run_id = await Ask.start(subject=self.counter)
        return JSONResponse({"run": run_id}, 202, headers={"X-Probe": "yes"})

    async def on_fail(self) -> None:
        self.counter.count += 1
        await Ask.start(subject=self.counter)
        raise HTTPException(409, "Not now.")

    async def on_deny(self) -> None:
        self.counter.count += 1
        raise PermissionDenied("Not you.")

    async def on_count(self) -> None:
        self.counter.count += 1

    async def on_wait(self) -> Response:
        await Counter.create(count=self.counter.id)
        await asyncio.sleep(1)
        return JSONResponse({"waited": True})

    async def on_publish(self) -> None:
        await publish("probe.pinged", note="hi")

    async def on_duplicate(self) -> Response:
        return JSONResponse({"count": self.counter.count})

    async def respond_to_check(self) -> Response:
        return Response(self.request.query_params["challenge"])
"""
PROBE_SUBSCRIBERS = """\
from datetime import datetime

from druks.services import Connection
from druks.signals import subscribe

from probe_code.models import Counter
from probe_code.workflows import Ask, Echo


@subscribe("probe.told", loud=True)
async def hear(counter_id: int, amount: int, **facts) -> None:
    counter = await Counter.get(id=counter_id)
    # Two events can run at the same time.
    counter.count = Counter.count + amount


@subscribe("probe.told", what="start")
async def start(counter_id: int, **facts) -> None:
    await Ask.start(subject=await Counter.get(id=counter_id))


@subscribe("probe.told", what="cancel")
async def cancel(counter_id: int, **facts) -> None:
    await Ask.cancel(await Counter.get(id=counter_id), failure="told")


@subscribe("probe.told", what="announce")
async def announce(counter_id: int, **facts) -> None:
    await (await Counter.get(id=counter_id)).announce("probe.repeated", counter_id=counter_id)


@subscribe("probe.told", what="loop")
async def announce_again(counter_id: int, **facts) -> None:
    counter = await Counter.get(id=counter_id)
    counter.count += 1
    await counter.announce("probe.told", counter_id=counter_id, what="loop")


@subscribe("probe.repeated")
async def start_again(counter_id: int, **facts) -> None:
    await Ask.start(subject=await Counter.get(id=counter_id))


@subscribe("cal_com.booking_created")
async def book(booking_uid: str, starts_at: datetime, **facts) -> None:
    await Counter.create(count=starts_at.year)
    if booking_uid == "uid-fails":
        raise RuntimeError("no luck")


@subscribe("gmail.email_received", sender="bo@example.com")
async def count_mail(sign_in: str, **facts) -> None:
    if (await Connection.get_or_none(sign_in)).login:
        await Counter.create(count=555)


@subscribe("postiz.order_read")
async def save_order(number: int, **facts) -> None:
    await Counter.create(count=number)


@subscribe("workflow.scheduled", workflow=Echo)
async def count_start(**facts) -> None:
    await Counter.create(count=777)
"""
PROBE_PAGES = """\
from druks import ui
from druks.db import db_session
from sqlalchemy import select

from probe_code.models import Counter


@ui.page("/")
async def counters():
    found = await db_session().scalars(select(Counter).order_by(Counter.id))
    return ui.Page(
        "Counters",
        blocks=[
            ui.Table(
                columns=[ui.TableColumn("Count"), ui.TableColumn("State")],
                rows=[
                    ui.TableRow(
                        [
                            ui.TextValue(
                                str(each.count),
                                link=ui.Link(page="counter", arguments={"counter_id": each.id}),
                            ),
                            ui.SubjectStatus(each, working="counting"),
                        ]
                    )
                    for each in found
                ],
            )
        ],
    )


@ui.page("/counters/{counter_id}", subject=Counter)
async def counter(counter_id: int, note: str = ""):
    found = await Counter.get(id=counter_id)
    return ui.Page(
        f"Counter {found.count}",
        status=ui.SubjectStatus(found),
        controls=[
            ui.Action(label="Add", operation="add_one", arguments={"counter_id": found.id})
        ],
        blocks=[
            ui.Text(note or "status:1:0"),
            ui.Section(name="ask", follows=found, blocks=[ui.GateControls(found)]),
        ],
    )


@counter.child("/state")
async def counter_state(counter_id: int, activity: bool = False, sign_in: str = ""):
    found = await Counter.get(id=counter_id)
    if activity:
        shown = {"subject_type": "connection", "subject_id": sign_in} if sign_in else found
        blocks = [ui.SubjectActivity(shown, limit=1), ui.SubjectActivity(shown)]
        return ui.Page("Activity", blocks=blocks)
    return ui.Page(str(await found.get_status()))
"""
# An app with settings, which each part of it reads.
DIALS_APP = """\
from typing import Annotated, Literal

from druks.apps import App, AppSettings, Choices
from pydantic import Field


async def list_rooms():
    level = (await Declared.settings()).level
    if level == 77:
        raise ValueError("the key is s3cret")
    return [{"value": name, "label": name} for name in ("hall", f"room-{level}")]


class Declared(App):
    name = "dials"
    navigation = ("dials",)

    class Settings(AppSettings):
        level: int = Field(default=1, title="Level", description="How loud it is.", lt=100)
        unit: Literal[1, 10] = 1
        room: Annotated[str, Choices(list_rooms)] = ""

        def clean(self):
            if self.level == 66:
                raise ValueError("the key is s3cret")
            if self.level == 13:
                return {"level": f"13 of {self.unit} is unlucky"}
            return {}
"""
DIALS_MODELS = """\
from druks.db import StoredSubject
from druks.durable.schemas import SubjectSummary
from sqlalchemy.orm import Mapped

from dials_code.app import Declared


class Dial(StoredSubject):
    level: Mapped[int]

    @classmethod
    async def list_summaries(cls, account):
        level = (await Declared.settings()).level
        return [SubjectSummary(id="1", key=f"level {level}")]
"""
DIALS_WORKFLOWS = """\
from druks.contrib.software_factory.app import SoftwareFactory
from druks.workflows import Gate, Workflow, step

from dials_code.app import Declared
from dials_code.models import Dial


class Turned(Gate):
    name = "turned"


class Turn(Workflow):
    subject = Dial

    async def run_multistep(self) -> dict:
        before = await self.read()
        await Turned.wait()
        return {"before": before, "step": await self.read(), "body": await read_level()}

    @step
    async def read(self) -> int:
        return await read_level()


async def read_level() -> int:
    return (await Declared.settings()).level


class ReadOthers(Workflow):
    async def run_multistep(self) -> None:
        await SoftwareFactory.settings()
"""
DIALS_ROUTES = """\
from fastapi import APIRouter

from dials_code.app import Declared

router = APIRouter(prefix="/reads")


@router.get("/level", operation_id="read_dials_level")
async def read_level() -> int:
    return (await Declared.settings()).level
"""
DIALS_PAGES = """\
from druks import ui

from dials_code.app import Declared


@ui.page("/")
async def dials():
    return ui.Page(f"Level {(await Declared.settings()).level}")
"""
DIALS_WEBHOOKS = """\
from druks.webhooks import Webhook

from dials_code.app import Declared


class Turns(Webhook):
    provider = "dials"
    category = "turns"

    async def request_is_authentic(self) -> bool:
        return True

    def get_delivery_key(self) -> None: ...

    def get_action(self) -> str:
        return "turn"

    async def on_turn(self) -> dict:
        return {"level": (await Declared.settings()).level}
"""
DIALS_SUBSCRIBERS = """\
from druks.signals import subscribe

from dials_code.app import Declared
from dials_code.models import Dial


@subscribe("dials.turned")
async def save_level(**facts) -> None:
    await Dial.create(level=(await Declared.settings()).level)
"""
PROBE_WORKFLOWS = """\
import asyncio
from datetime import datetime
from itertools import chain, repeat
from typing import Literal

from druks.accounts import Account
from druks.chat.workflows import ImproveInstructions
from druks.exceptions import PermissionDenied
from druks.db import atomic, db_session
from druks.sandbox import Sandbox, SandboxSecret
from druks.services import Connection
from druks.signals import publish
from druks.ui import Markdown
from druks.workflows import (
    FatalError,
    Gate,
    GateTimeout,
    OperatorReply,
    WaitFailed,
    Workflow,
    step,
)
from druks.workspaces import RepoWorkspace, Workspace
from pydantic import BaseModel, Field, model_validator

from probe_code.app import Declared, Drawing
from probe_code.models import Counter, Diary


class Stop(FatalError):
    code = "stopped"
    broadcast_topic = "probe.stopped"
    broadcast_facts = {"reason": "enough"}


class StopWithObject(FatalError):
    code = "stopped"
    broadcast_topic = "probe.stopped"
    broadcast_facts = {"reason": object()}


class Nightly(Workflow):
    every = "0 0 1 1 *"

    async def run(self) -> str:
        return "swept"


class Probe(Workflow):
    subject = Counter

    async def run_multistep(self) -> None: ...

    @step
    async def add(self) -> int:
        counter = await self.subject
        counter.count += 1
        await counter.save()
        return counter.count

    @step
    async def refuse(self) -> None:
        raise Stop("No more.")


class Recover(Probe):
    async def run_multistep(self, limit: int) -> dict:
        try:
            await self.refuse()
        except Stop as error:
            reason = str(error)
        count = await self.add()
        await self.announce("probe.added", count=count)
        return {"reason": reason, "is_full": count >= limit}


class ReadDiary(Workflow):
    subject = Diary

    async def run_multistep(self, is_locked: bool = False) -> None:
        if is_locked:
            raise FatalError("The diary has a lock.")
        await self.announce("diary.read", summary="Read the diary.")


class Raise(Probe):
    async def run_multistep(self) -> None:
        await self.refuse()


class RaiseObject(Probe):
    async def run_multistep(self) -> None:
        raise StopWithObject("No more.")


class Drift(Probe):
    # The third call of the app server goes another way, and a retry goes the first way again.
    turns = chain([True, False], repeat(True))

    async def run_multistep(self) -> None:
        await self.add()
        if next(self.turns):
            await self.add()
        else:
            await self.refuse()


class Tuned(Probe):
    class Settings(BaseModel):
        size: int = Field(1, title="Size", description="How much one time adds.")
        times: int = 2
        unit: Literal[1, 10] = 1

        @model_validator(mode="after")
        def check_total(self):
            if self.size * self.times > 100:
                raise ValueError("size for each of the times is more than 100")
            return self

    async def run_multistep(self) -> None:
        for _ in range((await self.settings()).times):
            await self.add_size()

    @step
    async def add_size(self) -> None:
        counter = await self.subject
        settings = await self.settings()
        counter.count += settings.size * settings.unit
        await counter.save()
        await asyncio.sleep(0.5)


class ReadOtherSettings(Probe):
    async def run_multistep(self) -> None:
        await Tuned.settings()


class Tidy(Probe):
    async def run_multistep(self) -> None:
        await self.add_and_tidy()

    @step
    async def add_and_tidy(self) -> int:
        counter = await self.subject
        if found := counter.count:
            return found
        counter.count = 1
        await counter.save()
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(0.5)
            counter.count += 10
            await counter.save()


class Finally(Probe):
    async def run_multistep(self) -> None:
        try:
            await self.add()
        finally:
            await self.add()


class Slow(Probe):
    async def run_multistep(self) -> None:
        await self.wait_and_add()

    @step
    async def wait_and_add(self) -> None:
        await self.add()
        await asyncio.sleep(2)
        await self.add()


class Unsaved(Probe):
    async def run_multistep(self) -> None:
        await self.give()

    @step(retries=3)
    async def give(self) -> dict:
        return {"value": object()}


class Typed(Probe):
    async def run_multistep(self) -> str:
        moment = await self.read_time()
        return f"{type(moment).__name__} {moment.year} {self.account_id}"

    @step
    async def read_time(self) -> datetime:
        return datetime(2026, 1, 2)


class ReadSubject(Probe):
    async def run_multistep(self) -> None:
        await self.subject


class ReadAccount(Probe):
    async def run_multistep(self) -> dict:
        return {"run": self.account.username, "step": await self.read_current()}

    @step
    async def read_current(self) -> str:
        return (await Account.get_current(db_session())).username


class ReadSignIn(Workflow):
    subject = Connection

    async def run_multistep(self) -> str:
        await self.announce("mail.read", summary="Read the mail.")
        return await self.read_login()

    @step
    async def read_login(self) -> str:
        return (await self.subject).login


class Together(Probe):
    async def run_multistep(self) -> None:
        await asyncio.gather(self.add(), self.add())


class Password(Gate):
    name = "password"
    word: str

    @classmethod
    async def on_wait(cls, workflow):
        counter = await workflow.subject
        counter.count += 100
        await counter.save()


class Greet(Workflow):
    async def run_multistep(self, name: str = "Ada") -> str:
        return f"Hello {name}"


class Converse(Probe):
    async def run_multistep(self) -> dict:
        await self.review(context="Look at this.")
        run_id = await Greet.start(subject=None, name="Bob")
        await Password.wait()
        is_answered = await self.sleep(0.1, label="Pausing", until="never")
        await self.add()
        await self.report([Markdown("Almost done.")])
        return {
            "action": self.journal.latest(OperatorReply).action,
            "word": self.journal.latest(Password).word,
            "is_answered": is_answered,
            "run_id": run_id,
            "cost": await self.get_cost(),
            "has_duration": (await self.get_duration()).total_seconds() > 0,
        }


class Ask(Probe):
    # Longer than the tests: a question that a test leaves open must not end during another.
    async def run_multistep(self, seconds: float = 3600, is_patient: bool = False) -> str:
        try:
            return (await Password.wait(ttl_seconds=seconds)).word
        except GateTimeout:
            if is_patient:
                return "nobody"
            raise


class Echo(Probe):
    async def run(self) -> None: ...


class Relay(Probe):
    async def run_multistep(self, counter_id: int) -> str:
        await Echo.start(subject=Counter(id=counter_id, count=0))
        return (await Password.wait(ttl_seconds=3600)).word


class Listen(Probe):
    async def run_multistep(self) -> str:
        try:
            facts = await self.wait("checks", label="Waiting for checks", ttl_seconds=120)
        except WaitFailed as error:
            return error.failure
        return facts["conclusion"]


class Tell(Workflow):
    async def run_multistep(self, id: int, what: str) -> str | None:
        counter = Counter(id=id)
        match what:
            case "password":
                await Password.answer(counter, workflow=Ask, word="sesame")
            case "checks":
                await Listen.answer(counter, "checks", conclusion="green")
            case "failure":
                await Listen.answer(counter, "checks", failure="red")
            case "cancel":
                await Ask.cancel(counter, failure="enough")
            case "replace":
                return await Ask.replace(subject=counter, seconds=3600)
            case "improve":
                return await ImproveInstructions.start(subject=None, instructions="Be kind.")


class Act(Workflow):
    async def run_multistep(self, id: int, what: str, is_failing: bool = False) -> None:
        await self.act(id, what, is_failing)

    @step
    async def act(self, id: int, what: str, is_failing: bool) -> None:
        counter = Counter(id=id)
        match what:
            case "password":
                await Password.answer(counter, workflow=Ask, word="sesame")
            case "checks":
                await Listen.answer(counter, "checks", conclusion="green")
            case "cancel":
                await Ask.cancel(counter, failure="enough")
            case "announce":
                await counter.announce("probe.acted", note="hi")
            case "publish":
                await publish("probe.published", note="hi")
            case "object":
                await publish("probe.published", note=object())
        if is_failing:
            raise Stop("No more.")


class Leave(Probe):
    async def run_multistep(self) -> None:
        await self.leave()

    @step
    async def leave(self) -> None:
        counter = await self.subject
        if not counter.count:
            async with atomic():
                counter.count = 1
                await counter.save()
                await Listen.cancel(counter, failure="left")
            await asyncio.sleep(60)


class Catch(Workflow):
    async def run_multistep(self) -> str:
        try:
            await Greet.start(subject=None)
        except PermissionDenied as error:
            return f"denied: {error}"
        except FatalError as error:
            return f"fatal: {error}"


class Describe(Probe):
    workspace_class = RepoWorkspace

    async def run_multistep(self) -> dict:
        [chart] = (await Declared.draw(topic="tides", step="draw")).charts
        text = await Declared.describe(chart=chart, charts=[chart], repo="acme/widget")
        assert self.journal.latest(Drawing).charts[0].id == chart.id
        return {"id": chart.id, "name": chart.name, "size": chart.size, "text": text}


class Peek(Probe):
    async def run_multistep(self) -> None:
        await Declared.peek()


class NoBrief(Probe):
    async def get_prompt_context(self, **context) -> dict:
        raise Stop("No brief.")

    async def run_multistep(self) -> None:
        await Declared.draw(topic="tides")


class Deploy(Probe):
    async def run_multistep(self) -> None:
        await Declared.deploy()


class OwnWorkspace(Workspace): ...


class Refuse(Probe):
    steps_reuse_sandbox = True
    sandbox = Sandbox(setup="setup.sh", script="make tools\\n", env={"COLOR": "1"})

    async def run_multistep(self, part: str) -> None:
        match part:
            case "a workspace class of its own":
                self.workspace_class = OwnWorkspace
                await Declared.draw(topic="tides")
            case "an after_agent hook":
                await Declared.hooked()
            case "allow_rig":
                await Declared.rigged()
            case "browser":
                await Declared.browsing()
            case "a SandboxSecret":
                secret = SandboxSecret(name="key", secret_id="1", host="acme.example")
                await Declared.draw(topic="tides", secrets=(secret,))


class DrawInStep(Probe):
    async def run_multistep(self) -> None:
        await self.draw()

    @step
    async def draw(self) -> None:
        await Declared.draw(topic="tides")


class AskInStep(Probe):
    async def run_multistep(self) -> None:
        await self.ask()

    @step
    async def ask(self) -> float:
        return await self.get_cost()


class AskInRun(Probe):
    async def run(self) -> None:
        await self.sleep(1, label="Pausing")
"""


DIARY = """\
apiVersion: druks/v1
kind: App
name: diary
description: Keeps the visits of a place.
records:
  - name: Place
    fields:
      - {name: title, type: text, key: true}
      - {name: note, type: text}
      - {name: log, type: text}
      - {name: opens_at, type: time}
      - {name: visits, type: Visit, many: true}
  - name: Visit
    fields:
      - {name: starts_at, type: time, key: true}
      - {name: ends_at, type: time}
  - name: Site
    fields:
      - {name: repo, type: repository, key: true}
      - {name: brief, type: text}
  - name: Meeting
    fields:
      - {name: booking_uid, type: text, key: true}
      - {name: starts_at, type: time}
      - {name: log, type: text}
    saves:
      onEvent:
        cal_com.booking_created: {}
        github.pr_review_submitted: {fields: {booking_uid: "{{ event.body }}"}}
workflows:
  - name: prepare
    record: Meeting
    runs: {onRecordAdd: true}
    steps:
      - {name: prepare, outputs: [{name: log, value: prepared}]}
  - name: remind
    record: Meeting
    runs:
      onEvent:
        cal_com.booking_created:
          when: "{{ event.event_type_id == 2 }}"
          actor: "{{ event.attendee_emails }}"
    steps:
      - {name: remind, outputs: [{name: note, type: text, value: reminded}]}
  - name: describe
    record: Place
    inputs:
      - {name: note}
    steps:
      - {name: absent, when: "{{ false }}", outputs: [{name: log, value: never}]}
      - name: describe
        outputs:
          - name: log
            value: "{{ workflow.note }}, {{ workflow.started_at }}, {{ workflow.since }}"
    outputs:
      - {name: log}
  - name: give_back
    record: Place
    steps:
      - name: copy
        outputs:
          - {name: opens_at, type: time, value: "{{ record.opens_at }}"}
          - {name: visits, type: Visit, many: true, value: "{{ record.visits }}"}
  - name: forget
    record: Place
    steps:
      - name: forget
        remove: visits
        where: "{{ row.starts_at < now }}"
  - name: postpone
    record: Place
    steps:
      - name: postpone
        outputs:
          - {name: opens_at, type: time, value: "2099-01-05T08:00:00Z"}
  - name: open
    record: Place
    runs: {onSchedule: opens_at}
    steps:
      - {name: open, outputs: [{name: log, value: open}]}
  - name: inspect
    record: Site
    needs: [brief]
    runs: {onSchedule: "0 0 1 1 *", skipUnchanged: true}
    steps:
      - {name: inspect, outputs: [{name: brief, value: "{{ record.brief }}!"}]}
  - name: close
    runs: {onSchedule: "0 0 1 1 *"}
    steps:
      - {name: close, outputs: [{name: note, type: text, value: closed}]}
    outputs: [{name: note}]
  - name: guide
    record: Visit
    steps:
      - {name: guide, fail: "Nobody came."}
  - name: refuse
    record: Place
    steps:
      - {name: refuse, fail: "{{ record.title }} is closed."}
"""
GREET = """\
apiVersion: druks/v1
kind: Workflow
name: greet-new-person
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
THANK = """\
apiVersion: druks/v1
kind: Workflow
name: thank-the-organizer
inputs:
  - {name: organizer_email, type: text}
runs:
  onEvent:
    cal_com.booking_created: {when: "{{ event.organizer_email != 'nobody@example.com' }}"}
steps:
  - name: thank
    outputs: [{name: note, type: text, value: "Thanks {{ workflow.organizer_email }}"}]
outputs: [{name: note}]
"""
PRAISE = """\
apiVersion: druks/v1
kind: Workflow
name: praise-a-person
inputs:
  - {name: person, type: text}
runs:
  onDemand: true
instructions:
  - name: praise
    description: Writes praise.
    prompt: "Praise {{ workflow.person }}."
    outputs:
      - {name: praise, type: text}
steps:
  - {name: write, instruction: praise}
outputs:
  - {name: praise}
"""
PRAISE_AS_AN_AGENT = """\
apiVersion: druks/v1
kind: Workflow
name: praise-as-an-agent
agent: "{{ workflow.reviewer }}"
inputs:
  - {name: reviewer, type: agent}
runs:
  onDemand: true
steps:
  - name: greet
    outputs: [{name: greeting, type: text, value: Hello}]
outputs:
  - {name: greeting}
"""
GREET_EACH = """\
apiVersion: druks/v1
kind: Workflow
name: greet-each
inputs:
  - {name: people, type: text, many: true}
runs:
  onDemand: true
steps:
  - name: greet
    uses: greet-new-person
    forEach: {person: "{{ workflow.people }}"}
outputs:
  - {name: greeting}
"""
OPEN_MAILBOX = """\
apiVersion: druks/v1
kind: Workflow
name: open-a-mailbox
inputs: [{name: mailbox, type: gmail}]
runs:
  onDemand: true
steps:
  - {name: open, outputs: [{name: opened, type: text, value: "{{ workflow.mailbox }}"}]}
outputs: [{name: opened}]
"""
LOOK_UP = """\
apiVersion: druks/v1
kind: Step
name: look-up-a-person
inputs:
  - {name: person, type: text}
outputs:
  - {name: summary, type: text}
prompt: "Look up {{ workflow.person }}."
browser: {readOnly: true}
"""
ERRANDS = """\
apiVersion: druks/v1
kind: App
name: errands
description: Does errands with scripts and services.
records:
  - name: Errand
    fields:
      - {name: title, type: text, key: true}
      - {name: note, type: text}
      - {name: size, type: number}
      - {name: approval, type: approval, of: [note]}
workflows:
  - name: measure
    record: Errand
    steps:
      - name: measure
        run: measure
        outputs:
          - {name: note, value: "{{ record.note }}!"}
          - {name: size}
  - name: confirm
    record: Errand
    steps:
      - {name: confirm, ask: [note], approves: approval}
  - name: chart
    runs: {onDemand: true}
    steps:
      - {name: draw, run: draw, outputs: [{name: chart, type: file}]}
      - {name: tell, run: tell}
    outputs: [{name: chart}]
  - name: publish_chart
    steps:
      - {name: draw, run: draw, outputs: [{name: chart, type: file}]}
      - name: upload
        call: postiz.upload_file
        with: {file: "{{ workflow.chart }}"}
        outputs: [{name: media_id, type: text}, {name: media_path, type: text}]
    outputs: [{name: media_id}]
  - name: poll
    steps:
      - name: poll
        run: poll
        outputs: [{name: is_done, type: boolean}]
        repeat: {until: "{{ workflow.is_done }}", every: 1, times: 3}
    outputs: [{name: is_done}]
  - name: follow
    runs: {onWorkflowFinished: [poll]}
    steps:
      - {name: follow, outputs: [{name: note, type: text, value: followed}]}
  - name: read_mail
    record: Errand
    inputs: [{name: host, type: user}]
    steps:
      - name: read
        actor: host
        call: gmail.get_message
        access: [gmail.read]
        with: {message_id: "{{ record.note }}"}
        outputs: [{name: subject, type: text}]
      - {name: file, run: file, actor: host, access: [gmail.modify]}
    outputs: [{name: subject}]
  - name: advise
    record: Errand
    inputs: [{name: host, type: user}]
    steps:
      - {name: advise, instruction: advise, actor: host, access: [gmail.modify]}
    outputs: [{name: advice}]
instructions:
  - name: advise
    prompt: "Advise {{ workflow.host }}."
    outputs: [{name: advice, type: text}]
"""
GUESTS = """\
apiVersion: druks/v1
kind: App
name: guests
records:
  - name: Guest
    fields:
      - {name: title, type: text, key: true}
      - {name: host, type: user}
      - {name: photo, type: file}
  - name: Mailbox
    fields:
      - {name: mailbox, type: gmail, key: true}
      - {name: note, type: text}
  - name: Party
    fields:
      - {name: title, type: text, key: true}
      - {name: seats, type: Seat, many: true}
  - name: Seat
    fields:
      - {name: name, type: text, key: true}
      - {name: host, type: user}
      - {name: note, type: text}
workflows:
  - name: welcome
    record: Guest
    runs: {onRecordAdd: true}
    inputs: [{name: host}, {name: photo}]
    steps:
      - {name: welcome, outputs: [{name: line, type: text, value: "Hi {{ record.host }}"}]}
    outputs: [{name: line}]
  - name: draw
    record: Guest
    steps:
      - {name: draw, run: draw, outputs: [{name: photo}]}
  - name: open
    record: Mailbox
    runs: {onDemand: true}
    steps:
      - {name: open, outputs: [{name: note, value: open}]}
  - name: lock
    record: Mailbox
    steps:
      - {name: lock, fail: "The mailbox has no key."}
  - name: invite
    record: Guest
    steps:
      - {name: invite, run: invite, outputs: [{name: host}, {name: photo, optional: true}]}
  - name: suggest
    record: Guest
    steps:
      - {name: suggest, instruction: suggest}
  - name: grade
    steps:
      - {name: grade, instruction: grade}
  - name: borrow
    record: Guest
    steps:
      - {name: borrow, uses: find-a-host}
  - name: hire
    record: Guest
    steps:
      - name: hire
        call: postiz.create_post
        with: {post: {text: Hired}}
        outputs: [{name: host, value: "bo@example.com"}]
  - name: seat
    record: Party
    steps:
      - {name: seat, run: seat, outputs: [{name: seats}]}
instructions:
  - name: suggest
    prompt: "Suggest a host."
    outputs: [{name: person, type: text}, {name: host, value: "{{ workflow.person }}"}]
  - name: grade
    prompt: "Grade the host."
    outputs: [{name: mark, type: text}, {name: points, type: number, value: "{{ workflow.mark }}"}]
"""
TOURS = """\
apiVersion: druks/v1
kind: App
name: tours
records:
  - name: Route
    fields:
      - {name: title, type: text, key: true}
      - {name: stops, type: Stop, many: true}
  - name: Stop
    label: Place to stop
    fields:
      - {name: title, type: text, key: true}
      - {name: text, type: text}
      - {name: approval, type: approval, of: [text]}
  - name: Group
    fields:
      - {name: title, type: text, key: true}
      - {name: guide, type: agent, editable: true}
      - {name: helpers, type: agent, many: true, editable: true}
      - {name: voice, type: agent, choices: [guide-ada], editable: true}
      - {name: shifts, type: Shift, many: true}
  - name: Shift
    fields:
      - {name: title, type: text, key: true}
      - {name: guide, type: agent}
  - name: Request
    fields:
      - {name: title, type: text, key: true}
      - {name: guide, type: agent}
    saves:
      onEvent:
        github.pr_review_submitted:
          when: "{{ event.repo == 'acme/tours' }}"
          fields: {title: "{{ event.body }}", guide: "{{ event.branch }}"}
workflows:
  - name: welcome
    record: Group
    runs: {onRecordAdd: true}
    inputs:
      - {name: guide, optional: true}
      - {name: helpers, optional: true}
      - {name: voice, optional: true}
    steps:
      - {name: welcome, outputs: [{name: note, type: text, value: welcome}]}
  - name: staff
    record: Group
    steps:
      - {name: pick, run: pick, outputs: [{name: guide}]}
      - {name: fill, run: fill, outputs: [{name: shifts}]}
  - name: close
    record: Route
    steps:
      - {name: close, fail: "No tour goes there."}
  - name: plan
    record: Stop
    runs: {onDemand: true}
    steps:
      - {name: pick, outputs: [{name: text, value: picked}]}
      - {name: draft, instruction: draft}
      - {name: absent, when: "{{ false }}", outputs: [{name: text, value: never}]}
      - {name: review, ask: [text], approves: approval, requestChanges: draft}
      - {name: publish, outputs: [{name: text, value: "{{ record.text }}!"}]}
instructions:
  - name: draft
    prompt: "Draft {{ record.title }}."
    outputs: [{name: text}]
"""
FIND_A_HOST = """\
apiVersion: druks/v1
kind: Workflow
name: find-a-host
runs: {onDemand: true}
steps:
  - {name: find, outputs: [{name: host, type: user, value: "bo@example.com"}]}
outputs: [{name: host}]
"""
INBOX = """\
apiVersion: druks/v1
kind: App
name: inbox
records:
  - name: Mail
    fields:
      - {name: message_id, type: text, key: true}
      - {name: subject, type: text}
      - {name: host, type: user}
      - {name: log, type: text}
    saves: {onEvent: {gmail.email_received: {}}}
workflows:
  - name: greet
    record: Mail
    runs: {onRecordAdd: true}
    steps:
      - {name: greet, outputs: [{name: log, value: greeted}]}
"""
SORT = """\
apiVersion: druks/v1
kind: Workflow
name: sort-app-server-mail
runs: {onEvent: {gmail.email_received: {}}}
inputs:
  - {name: account, type: gmail}
  - {name: sender, type: text}
steps:
  - name: sort
    outputs: [{name: note, type: text, value: "From {{ workflow.sender }}"}]
outputs: [{name: note}]
"""
# The watcher of Gmail that Druks ships, with a cron that never comes in a test.
WATCH = (
    (TESTS.parent / "druks/services/gmail/watchers" / "gmail-new-emails.yaml")
    .read_text()
    .replace("*/5 * * * *", "0 0 1 1 *")
)
# The first call of its client says what the poll does next.
READ_ORDERS = """\
apiVersion: druks/v1
kind: Watcher
name: read-orders
watches: postiz
runs: {onSchedule: "0 0 1 1 *"}
emits: {name: postiz.order_read, fields: [{name: number, type: number}]}
with: {shop: north}
run: |
  import asyncio
  import os
  import sys
  from datetime import datetime

  async def poll(client, position, shop):
      sys.polls = getattr(sys, "polls", 0) + 1
      page = await client.read_page(position, shop=shop, at=[sys.polls, os.getpid()])
      number = 0
      match page["then"]:
          case "read":
              orders = await asyncio.gather(*(client.get_order(id) for id in page["orders"]))
              return page["cursor"], [{"number": each["number"], "at": 1} for each in orders]
          case "catch":
              try:
                  await client.get_order(0)
              except Exception as error:
                  number = len(str(error))
          case "change":
              await getattr(client, "get_order" if sys.polls % 2 else "get_item")(1)
          case "stop early" if sys.polls % 2 != page["at"] % 2:
              await client.get_order(1)
          case "give a time":
              await client.get_order(datetime.now())
          case "redirect":
              await client.request(1, follow_redirects=True)
          case "exit":
              sys.exit()
          case "wait":
              await asyncio.sleep(30)
          case "fail":
              raise ValueError(f"No order in {shop}.")
          case name if name != "stop early":
              await getattr(client, name)(1)
      return page["cursor"], [{"number": number}]
"""
SURVEY = """\
apiVersion: druks/v1
kind: Workflow
name: survey-a-repo
agent: surveyor
inputs:
  - {name: repo, type: repository}
runs:
  onDemand: true
instructions:
  - name: survey
    prompt: "Survey {{ workspace.repo }} in {{ workspace.repo_path }}."
    outputs: [{name: summary, type: text}]
steps:
  - {name: count, run: count}
  - {name: survey, instruction: survey}
outputs: [{name: summary}]
"""
PUBLISH_ONCE = """\
apiVersion: druks/v1
kind: Workflow
name: publish-a-text-once
inputs: [{name: text, type: text}]
runs:
  onDemand: true
steps:
  - name: publish
    call: postiz.create_post
    once: true
    with: {post: {text: "{{ workflow.text }}"}}
"""
TEST_A_PERSON = """\
apiVersion: druks/v1
kind: Workflow
name: test-a-person
inputs: [{name: person, type: user}]
runs:
  onDemand: true
steps:
  - {name: test, run: test, outputs: [{name: grade, type: text}]}
outputs: [{name: grade}]
"""
ASK_FOR_A_TEST = """\
apiVersion: druks/v1
kind: Workflow
name: ask-for-a-test
inputs: [{name: person, type: text}]
runs:
  onDemand: true
steps:
  - {name: take, uses: test-a-person}
outputs: [{name: grade}]
"""
FILES = BULLETIN | {
    "ask-for-a-test.yaml": ASK_FOR_A_TEST,
    "errands.yaml": ERRANDS,
    "guests.yaml": GUESTS,
    "tours.yaml": TOURS,
    "find-a-host.yaml": FIND_A_HOST,
    "inbox.yaml": INBOX,
    "sort.yaml": SORT,
    "watch.yaml": WATCH,
    "publish-once.yaml": PUBLISH_ONCE,
    "read-orders.yaml": READ_ORDERS,
    "survey.yaml": SURVEY,
    "test-a-person.yaml": TEST_A_PERSON,
    "diary.yaml": DIARY,
    "greet.yaml": GREET,
    "greet-each.yaml": GREET_EACH,
    "praise.yaml": PRAISE,
    "thank.yaml": THANK,
    "praise-as-an-agent.yaml": PRAISE_AS_AN_AGENT,
    "look-up.yaml": LOOK_UP,
    "open-a-mailbox.yaml": OPEN_MAILBOX,
}


@pytest.fixture(scope="module")
def apps_engine() -> Iterator[Engine]:
    """An apps database, as ``druks init-db`` makes it."""
    server = create_engine_from_url(TEST_DATABASE_URL).execution_options(
        isolation_level="AUTOCOMMIT"
    )
    name = worker_name("druks_test_app_server")
    with server.connect() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        connection.execute(text(f"CREATE DATABASE {name}"))
    engine = create_engine_from_url(
        make_url(TEST_DATABASE_URL).set(database=name).render_as_string(hide_password=False)
    )
    _, _, history = get_app_server_history(engine.url.render_as_string(hide_password=False))
    command.upgrade(history, "head")
    # The login that owns the tables of the apps, with the rights that ``druks init-db``
    # gives and the password that web sets at its start.
    tables = get_tables_login_name(name)
    settings = SimpleNamespace(
        apps_database_url=SecretStr(engine.url.render_as_string(hide_password=False)),
        secrets_key=SecretStr(os.environ["DRUKS_SECRETS_KEY"]),
    )
    logins = (tables, get_app_server_login_name(name))
    with engine.begin() as connection:
        for login in logins:
            if not connection.scalar(
                text("SELECT 1 FROM pg_roles WHERE rolname = :login"), {"login": login}
            ):
                connection.execute(text(f"CREATE ROLE {login} LOGIN"))
        connection.execute(text(f"GRANT CONNECT ON DATABASE {name} TO {tables}"))
        connection.execute(text(f"CREATE SCHEMA {BACKUP_SCHEMA}"))
        for schema in ("public", BACKUP_SCHEMA):
            connection.execute(text(f"GRANT CREATE, USAGE ON SCHEMA {schema} TO {tables}"))
        set_tables_password(connection, settings)
    let_tables_login_write_copies(engine)
    yield engine
    engine.dispose()
    with server.connect() as connection:
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        for login in logins:
            connection.execute(text(f"DROP ROLE {login}"))
    server.dispose()


@pytest.fixture(scope="module")
def app_server(tmp_path_factory, apps_engine) -> Iterator[AppServer]:
    """An app server with Bulletin, the apps ``probe``, ``dials`` and ``diary``, and their
    tables."""
    folder = tmp_path_factory.mktemp("runs")
    write_probe(folder / "site")
    write_app(folder / "site", "broken_import", workflows=BROKEN_WORKFLOWS)
    database_url = apps_engine.url.render_as_string(hide_password=False)
    subprocess.run(
        [sys.executable, "-c", MAKE_TABLES, *APPS],
        env=get_environment(folder, database_url),
        input=json.dumps(FILES),
        text=True,
        check=True,
    )
    with serve(folder, database_url) as app_server:
        answer = app_server.put_files(FILES)
        assert answer.status_code == 200, answer.text
        yield app_server


@pytest.fixture
def counter(apps_engine) -> SimpleNamespace:
    """A row of ``probe``: its subject, and a read of its count."""
    with apps_engine.begin() as connection:
        id = connection.scalar(
            text(
                "INSERT INTO probe_counter (count, created_at, updated_at) "
                "VALUES (0, now(), now()) RETURNING id"
            )
        )

    def read() -> int:
        with apps_engine.connect() as connection:
            return connection.scalar(
                text("SELECT count FROM probe_counter WHERE id = :id"), {"id": id}
            )

    return SimpleNamespace(subject={"type": "counter", "id": str(id)}, read=read)


def list_receipts(engine: Engine, run_id: str) -> list[tuple]:
    with engine.connect() as connection:
        rows = connection.execute(
            select(Receipt.position, Receipt.name, Receipt.result).where(Receipt.run_id == run_id)
        )
        return [tuple(row) for row in rows]


@pytest.fixture
def receiver() -> Iterator[SimpleNamespace]:
    """An address that takes posts. It answers the next ``failures`` requests with 500, and
    each request after the next of ``delays``, in seconds."""
    fake = SimpleNamespace(requests=[], failures=0, delays=[])

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.requests.append((self.headers["Idempotency-Key"], body["text"]))
            if fake.delays:
                time.sleep(fake.delays.pop(0))
            self.send_response(500 if fake.failures else 200)
            fake.failures = max(0, fake.failures - 1)
            self.end_headers()

        def log_message(self, *args) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}/in"
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def post(apps_engine, receiver) -> SimpleNamespace:
    """A post of Bulletin for ``receiver``."""
    with apps_engine.begin() as connection:
        id = connection.scalar(
            text(
                "INSERT INTO bulletin_post (title, text, address, created_at, updated_at) "
                "VALUES (:title, '# Notes', :address, now(), now()) RETURNING id"
            ),
            {"title": receiver.url, "address": receiver.url},
        )

    def is_delivered() -> bool:
        with apps_engine.connect() as connection:
            delivered_at = connection.scalar(
                text("SELECT delivered_at FROM bulletin_post WHERE id = :id"), {"id": id}
            )
        return bool(delivered_at)

    return SimpleNamespace(subject={"type": "bulletin_post", "id": id}, is_delivered=is_delivered)


def test_bulletin_delivers_a_post_one_time_when_core_calls_twice(app_server, receiver, post):
    first = app_server.take_step("deliver-1", "bulletin.deliver", subject=post.subject)
    again = app_server.take_step("deliver-1", "bulletin.deliver", subject=post.subject)

    assert first == {"op": "step", "position": 0, "name": "send", "result": None}
    assert again == first
    assert receiver.requests == [("deliver-1:deliver", "# Notes")]
    assert post.is_delivered()
    assert app_server.take_step("deliver-1", "bulletin.deliver", [first], subject=post.subject) == {
        "op": "done",
        "result": None,
    }


def test_a_step_that_raises_runs_again_and_the_body_gets_its_error(
    app_server, receiver, post, apps_engine
):
    receiver.failures = 1

    failed = app_server.take_step("deliver-2", "bulletin.deliver", subject=post.subject)

    assert (failed["op"], failed["position"], failed["name"]) == ("error", 0, "send")
    assert (failed["retryable"], failed["retries"]) == (True, 1)
    assert list_receipts(apps_engine, "deliver-2") == []
    ended = app_server.take_step("deliver-2", "bulletin.deliver", [failed], subject=post.subject)
    # Python cannot load an httpx.HTTPStatusError again.
    assert (ended["op"], ended["code"]) == ("failed", "")
    assert ended["error"].startswith("HTTPStatusError: Server error '500 Internal Server Error'")
    answer = app_server.take_step("deliver-2", "bulletin.deliver", subject=post.subject)
    assert answer["op"] == "step"
    assert len(receiver.requests) == 2


def test_a_body_catches_the_error_of_a_step_and_goes_on(app_server, counter):
    refused, added, announced, done = app_server.run(
        "recover", "probe.recover", subject=counter.subject, input={"limit": 1}
    )

    assert (refused["op"], refused["retryable"]) == ("error", False)
    assert added == {"op": "step", "position": 1, "name": "add", "result": 1}
    assert announced == {
        "op": "announce",
        "position": 2,
        "topic": "probe.added",
        "facts": {"count": 1},
        "is_feed_only": False,
    }
    assert done["result"] == {"reason": "No more.", "is_full": True}
    assert counter.read() == 1


def test_a_fatal_error_ends_the_run_with_its_code(app_server, counter):
    refused = app_server.take_step("raise", "probe.raise", subject=counter.subject)

    assert app_server.take_step("raise", "probe.raise", [refused], subject=counter.subject) == {
        "op": "failed",
        "error": "No more.",
        "code": "stopped",
        "broadcast_topic": "probe.stopped",
        "broadcast_facts": {"reason": "enough"},
    }


def test_facts_that_json_cannot_hold_do_not_hide_the_reason_of_a_failure(app_server, counter):
    failed = app_server.take_step("raise-object", "probe.raise_object", subject=counter.subject)

    assert (failed["op"], failed["code"], failed["broadcast_topic"]) == ("failed", "stopped", "")
    assert failed["error"].startswith("No more. No subscriber hears probe.stopped")


def test_a_log_line_of_a_call_names_the_run_and_the_position(app_server, counter):
    refused = app_server.take_step(
        "logged", "probe.recover", subject=counter.subject, input={"limit": 1}
    )
    app_server.take_step(
        "logged",
        "probe.recover",
        [refused],
        subject={"type": "counter", "id": "0"},
        input={"limit": 1},
    )

    assert "[run logged, position 1] The step add failed." in app_server.log.read_text()


def test_a_body_does_not_go_on_past_its_answer(app_server, counter, apps_engine):
    answer = app_server.take_step("finally", "probe.finally", subject=counter.subject)

    assert (answer["position"], answer["result"]) == (0, 1)
    assert counter.read() == 1
    assert list_receipts(apps_engine, "finally") == [(0, "add", 1)]


def test_the_history_and_the_body_must_agree(app_server, counter, apps_engine):
    other = {"op": "step", "position": 0, "name": "other", "result": None}
    added = {"op": "step", "position": 0, "name": "refuse", "result": None}

    assert app_server.take_step("m-1", "probe.raise", [other], subject=counter.subject) == {
        "op": "mismatch",
        "position": 0,
        "expected": "step other",
        "found": "step refuse",
    }
    assert app_server.take_step("m-1", "probe.raise", [added, other], subject=counter.subject) == {
        "op": "mismatch",
        "position": 1,
        "expected": "step other",
        "found": "the end",
    }
    with apps_engine.begin() as connection:
        connection.execute(
            Receipt.__table__.insert().values(run_id="m-2", position=0, name="other", result=1)
        )
    answer = app_server.take_step("m-2", "probe.raise", subject=counter.subject)
    assert (answer["op"], answer["expected"], answer["found"]) == (
        "mismatch",
        "step other",
        "step refuse",
    )


@pytest.mark.parametrize(
    ("kind", "history", "operation"),
    [
        ("probe.drift", [{"op": "step", "name": "add", "result": "many"}], "step add"),
        (
            "probe.ask",
            [
                {"op": "step", "name": "password._on_wait", "result": None},
                {"op": "gate", "name": "password", "result": {"word": ["a", "b"]}},
            ],
            "gate password",
        ),
    ],
)
def test_a_saved_result_that_the_code_cannot_read_ends_the_run_at_its_position(
    app_server, counter, kind, history, operation
):
    saved = [entry | {"position": position} for position, entry in enumerate(history)]

    answer = app_server.take_step("unread", kind, saved, subject=counter.subject)

    last = len(saved) - 1
    assert (answer["op"], answer["position"], answer["expected"]) == ("mismatch", last, operation)
    error = str(instructions.get_end_error(answer))
    assert f"cannot read the saved result of its operation {last}, '{operation}'" in error
    assert "Retry the workflow to do this operation again." in error
    assert counter.read() == 0


def test_an_input_that_the_new_code_refuses_says_to_start_the_workflow_again(app_server, counter):
    history = [{"op": "gate", "name": "password", "position": 0, "result": {"word": "a"}}]

    def fail(history: list[dict]) -> str:
        answer = app_server.take_step(
            "input", "probe.ask", history, subject=counter.subject, input={"seconds": "long"}
        )
        assert answer["op"] == "failed"
        return answer["error"]

    assert "start the workflow again" in fail(history)
    # Nothing ran before the first call, so the person gave this input.
    assert "new code" not in fail([])


def test_the_app_server_refuses_a_request_for_another_release(app_server):
    def ask(release: str) -> httpx.Response:
        owner = {"app": "probe", "release": release}
        return app_server.call("POST", "/_druks/timers", json.dumps(owner).encode())

    refused = ask("r0")

    assert (refused.status_code, refused.json()["code"]) == (409, "other_release")
    assert ask("r1").status_code == 200


def test_a_step_stops_when_core_closes_the_connection(app_server, counter, apps_engine):
    app_server.client.timeout = 1
    try:
        with pytest.raises(httpx.ReadTimeout):
            app_server.post_step("slow", "probe.slow", subject=counter.subject)
    finally:
        app_server.client.timeout = 60
    # The step adds again two seconds after it starts.
    time.sleep(2)

    assert counter.read() == 1
    assert list_receipts(apps_engine, "slow") == []


def test_a_second_call_of_a_run_stops_the_first_one(app_server, counter):
    with ThreadPoolExecutor() as pool:
        first = pool.submit(app_server.post_step, "again", "probe.slow", subject=counter.subject)
        while not counter.read():
            time.sleep(0.05)
        second = app_server.take_step("again", "probe.slow", subject=counter.subject)

    assert (first.result().status_code, first.result().json()["code"]) == (499, "replaced")
    assert second["op"] == "step"
    # Each copy adds when it starts, and again two seconds later.
    assert counter.read() == 3


def test_a_second_call_waits_for_the_end_of_the_first_one(app_server, counter):
    with ThreadPoolExecutor() as pool:
        first = pool.submit(app_server.post_step, "tidy", "probe.tidy", subject=counter.subject)
        while not counter.read():
            time.sleep(0.05)
        second = app_server.take_step("tidy", "probe.tidy", subject=counter.subject)
        first.result()

    # The first copy adds 1, and 10 while it stops. The second one reads both.
    assert second["result"] == 11


def test_a_result_that_json_cannot_hold_gets_no_other_try(app_server, counter):
    answer = app_server.take_step("unsaved", "probe.unsaved", subject=counter.subject)

    assert (answer["op"], answer["retryable"]) == ("error", False)
    ended = app_server.take_step("unsaved", "probe.unsaved", [answer], subject=counter.subject)
    assert "cannot save its result as JSON" in ended["error"]


def test_the_return_type_reads_a_saved_result(app_server, counter):
    answer = app_server.take_step("typed", "probe.typed", subject=counter.subject)

    assert answer["result"] == "2026-01-02T00:00:00"
    ended = app_server.take_step("typed", "probe.typed", [answer], subject=counter.subject)
    assert ended["result"] == "datetime 2026 account-1"


@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("probe.read_subject", "No database session is bound"),
        ("probe.read_other_settings", "only those of probe.read_other_settings"),
        ("probe.together", "one operation at a time"),
    ],
)
def test_the_app_server_refuses_what_a_body_cannot_do(
    app_server, counter, apps_engine, kind, error
):
    answer = app_server.take_step(kind, kind, subject=counter.subject)

    assert (answer["op"], error in answer["error"]) == ("failed", True), answer
    assert list_receipts(apps_engine, kind) == []


def test_the_app_server_runs_only_the_workflows_that_it_loaded(app_server, empty_app_server):
    def get_refusal(answer: httpx.Response) -> tuple[int, str]:
        return answer.status_code, answer.json()["code"]

    assert get_refusal(app_server.post_step("r", "probe.missing")) == (404, "no_workflow")
    # The workflows of an app that ships with Druks run in web.
    assert get_refusal(app_server.post_step("r", "software_factory.review")) == (404, "no_workflow")
    failed = app_server.post_step("r", "broken_import.early")
    assert get_refusal(failed) == (503, "app_failed")
    assert "no such library" in failed.text
    assert get_refusal(empty_app_server.post_step("r", "probe.raise")) == (409, "no_files")


read_copies = AsyncMock(return_value={})


async def test_web_calls_again_after_an_error_of_a_proxy_and_takes_no_unsigned_answer(receiver):
    receiver.failures = 1
    app_server_client = client.AppServerClient(receiver.url, release="r1", secret=SECRET)
    read_rows = AsyncMock(return_value={})

    with pytest.raises(FatalError, match="no right signature: HTTP 200"):
        await app_server_client.send_step_request("r", {"text": "any"}, read_rows)

    # The second try sends the rows as they are then.
    assert len(receiver.requests) == read_rows.await_count == 2


async def test_a_long_call_starts_the_time_to_give_up_again(receiver, monkeypatch):
    monkeypatch.setattr(client, "GIVE_UP_SECONDS", 1)
    receiver.failures = 2
    receiver.delays = [0, 1.2]
    app_server_client = client.AppServerClient(receiver.url, release="r1", secret=SECRET)

    # The third answer has no signature, so the call got past the second failure.
    with pytest.raises(FatalError, match="HTTP 200"):
        await app_server_client.send_step_request("r", {"text": "any"}, read_copies)


async def test_a_request_that_an_install_held_goes_to_the_new_app_server(app_server):
    app_server_client = client.AppServerClient("http://127.0.0.1:1", release="r0", secret=b"before")
    app_server_client.hold_requests()
    held = asyncio.create_task(app_server_client.list_held_timers("probe"))
    await asyncio.sleep(0)

    app_server_client.switch_to(app_server.url, release="r1", secret=SECRET)
    app_server_client.resume_requests()

    assert await held == {}


async def test_an_app_server_with_another_secret_fails_the_run_at_once(app_server):
    app_server_client = client.AppServerClient(app_server.url, release="r1", secret=b"another")

    with pytest.raises(FatalError, match="HTTP 401 .* DRUKS_APP_SERVER_SECRET"):
        await app_server_client.send_step_request("r", {}, read_copies)


@pytest.mark.parametrize("kind", ["probe.draw_in_step", "probe.ask_in_step", "probe.ask_in_run"])
def test_an_operation_of_core_in_a_step_fails_and_says_where_to_call_it(app_server, counter, kind):
    answer = app_server.take_step(kind, kind, subject=counter.subject)
    ended = app_server.take_step(kind, kind, [answer], subject=counter.subject)

    assert (answer["op"], ended["op"]) == ("error", "failed")
    assert "Call it in run_multistep()" in ended["error"]


@pytest.mark.parametrize(
    ("error_class", "end"),
    [
        ("PermissionDenied", {"op": "done", "result": "denied: No."}),
        ("FatalError", {"op": "done", "result": "fatal: No."}),
        # The body catches no error of this class. The run keeps the code.
        ("OtherError", {"op": "failed", "error": "No.", "code": "other"}),
    ],
)
def test_the_body_gets_the_error_of_an_operation_of_core(app_server, error_class, end):
    asked = app_server.take_step("catch", "probe.catch")
    assert (asked["op"], asked["name"], asked["input"]) == ("start", "probe.greet", {})
    error = {"class": error_class, "message": "No.", "code": "other"}
    refused = {"op": "start", "position": 0, "name": "probe.greet", "error": error}

    ended = app_server.take_step("catch", "probe.catch", [refused])

    assert end.items() <= ended.items()


ERROR = {"op": "error", "name": "send"}
SENT = {"op": "step", "name": "send"}
READ = {"op": "step", "name": "read"}
ANNOUNCED = {"op": "announce", "topic": "sent"}
FAILED = {"op": "failed"}
GATE = {"op": "gate", "name": "review"}
DRAWN = {"op": "instruction", "name": "step.draw"}
FETCHED = {"op": "step", "name": "step.fetch"}
FETCH = {"op": "run", "name": "step.fetch"}
VALUES = {"op": "values", "name": "step.fetch"}


@pytest.mark.parametrize(
    ("answers", "failed_operations", "position"),
    [
        # The body caught the error, and went on.
        ([READ, ERROR, READ, FAILED], set(), 1),
        # The body tried the step again itself.
        ([ERROR, SENT, READ, ANNOUNCED, FAILED], set(), 2),
        ([ANNOUNCED, FAILED], set(), 0),
        # Nobody answered the gate in time.
        ([READ, GATE, FAILED], {1}, 1),
        # The body asked again, and got an answer.
        ([READ, GATE, GATE, READ, FAILED], {1}, 3),
        # A person stopped the run at the gate.
        ([READ, GATE], set(), 1),
        # The body refused the reply. The step before the gate runs again, as in web.
        ([READ, GATE, FAILED], set(), 0),
        # A person can correct the row before the script of a step runs again.
        ([READ, FETCHED, FETCH, FAILED], {2}, 1),
        # A person can correct the repository of the row before core reads its commit again.
        # Druks stopped in the call of a step.
        ([READ, FETCHED, FETCH | {"op": "call"}], set(), 1),
        # The step that saves the answer failed. The script does not run again.
        ([FETCHED, FETCH, ERROR, FAILED], set(), 2),
        # Core refused a user that the step writes. The retry asks core again.
        ([FETCHED, FETCH, VALUES, ERROR, FAILED], set(), 2),
        # The agent finished, and the body failed after it.
        ([READ, DRAWN, ANNOUNCED, FAILED], set(), 1),
    ],
)
def test_a_retry_starts_from_the_operation_that_failed(answers, failed_operations, position):
    assert get_retry_position(answers, failed_operations) == position


async def test_an_app_server_that_cannot_reach_its_receipts_runs_no_step(
    tmp_path, receiver, monkeypatch
):
    monkeypatch.setattr(client, "GIVE_UP_SECONDS", 0)
    with serve(tmp_path) as app_server:
        app_server.put_files(BULLETIN)
        subject = {"type": "bulletin_post", "id": 1}
        answer = app_server.post_step("r", "bulletin.deliver", subject=subject)

        with pytest.raises(FatalError, match="does not answer: the app server had an error"):
            await client.AppServerClient(
                app_server.url, release="r1", secret=SECRET
            ).send_step_request("r", json.loads(answer.request.content), read_copies)

    assert answer.status_code == 500
    assert receiver.requests == []


@pytest.fixture
def place(apps_engine, request) -> SimpleNamespace:
    """A row of ``diary`` with two visits: its subject, and a call that runs SQL on it."""

    def execute(sql: str) -> list[tuple]:
        with apps_engine.begin() as connection:
            result = connection.execute(text(sql), {"id": id, "title": request.node.name})
            return [tuple(row) for row in result] if result.returns_rows else []

    id = None
    [(id,)] = execute(
        "INSERT INTO diary_place (title, note, opens_at, created_at, updated_at) "
        "VALUES (:title, 'old', '2026-01-05T08:00:00Z', now(), now()) RETURNING id"
    )
    execute(
        "INSERT INTO diary_visit (_place_id, starts_at, ends_at, created_at, updated_at) VALUES "
        "(:id, '2026-01-10T08:00:00Z', '2026-01-10T09:00:00Z', now(), now()), "
        "(:id, '2099-02-10T08:00:00Z', '2099-02-10T09:00:00Z', now(), now())"
    )
    return SimpleNamespace(subject={"type": "place", "id": id}, execute=execute)


@pytest.fixture
def stop(apps_engine, request) -> SimpleNamespace:
    """A row of ``tours`` in the list of a route: its subject, the id of its route, and a call
    that runs SQL on it."""

    def execute(sql: str) -> list[tuple]:
        with apps_engine.begin() as connection:
            result = connection.execute(text(sql), {"id": id, "title": request.node.name})
            return [tuple(row) for row in result] if result.returns_rows else []

    id = None
    [(route_id,)] = execute(
        "INSERT INTO tours_route (title, created_at, updated_at) "
        "VALUES (:title || ' route', now(), now()) RETURNING id"
    )
    [(id,)] = execute(
        "INSERT INTO tours_stop (title, _route_id, created_at, updated_at) "
        f"VALUES (:title, {route_id}, now(), now()) RETURNING id"
    )
    return SimpleNamespace(subject={"type": "stop", "id": id}, route_id=route_id, execute=execute)


@pytest.fixture
def errand(apps_engine, request) -> SimpleNamespace:
    """A row of ``errands``: its subject, and a call that runs SQL on it."""

    def execute(sql: str) -> list[tuple]:
        with apps_engine.begin() as connection:
            result = connection.execute(text(sql), {"id": id, "title": request.node.name})
            return [tuple(row) for row in result] if result.returns_rows else []

    id = None
    [(id,)] = execute(
        "INSERT INTO errands_errand (title, note, created_at, updated_at) "
        "VALUES (:title, 'mail-1', now(), now()) RETURNING id"
    )
    return SimpleNamespace(subject={"type": "errand", "id": id}, execute=execute)


def test_a_workflow_of_a_file_reads_what_core_sends_and_writes_its_values(app_server, place):
    history = app_server.run(
        "describe",
        "diary.describe",
        subject=place.subject,
        input={"note": "new"},
        since="2026-02-01T10:00:00Z",
    )

    log = "new, 2026-03-01T15:30:00+05:30, 2026-02-01T15:30:00+05:30"
    assert [(each["op"], each.get("name") or each.get("facts")) for each in history] == [
        ("step", "run.values"),
        ("announce", {"summary": "inputs: note"}),
        ("step", "step.absent"),
        ("announce", {"summary": "absent"}),
        ("step", "step.describe"),
        ("step", "step.describe.write"),
        ("announce", {"summary": "describe: log"}),
        ("done", None),
    ]
    assert history[3]["topic"] == "step.skipped"
    assert history[-1]["result"] == {"log": log}
    assert place.execute("SELECT note, log FROM diary_place WHERE id = :id") == [("new", log)]


def test_a_step_that_gives_times_back_keeps_the_edit_of_a_person(app_server, place):
    history = []
    for _ in range(2):
        history.append(
            app_server.take_step("give-back", "diary.give_back", history, subject=place.subject)
        )
    assert history[-1]["name"] == "step.copy"
    # A person edits the row after the step read it and before the step writes.
    place.execute("UPDATE diary_place SET opens_at = '2030-01-01T00:00:00Z' WHERE id = :id")
    place.execute("UPDATE diary_visit SET ends_at = '2030-01-01T00:00:00Z' WHERE _place_id = :id")

    *_, written, done = app_server.run(
        "give-back", "diary.give_back", history, subject=place.subject
    )

    assert (written["name"], written["result"]["written"]) == ("step.copy.write", [])
    assert done["op"] == "done"
    edited = [(2030,)]
    assert (
        place.execute("SELECT extract(year FROM opens_at)::int FROM diary_place WHERE id = :id")
        == edited
    )
    assert (
        place.execute(
            "SELECT DISTINCT extract(year FROM ends_at)::int FROM diary_visit WHERE _place_id = :id"
        )
        == edited
    )


def test_a_step_removes_rows(app_server, place):
    *_, done = app_server.run("forget", "diary.forget", subject=place.subject)

    assert done["op"] == "done"
    assert place.execute(
        "SELECT extract(month FROM starts_at)::int FROM diary_visit WHERE _place_id = :id"
    ) == [(2,)]


def test_a_step_with_fail_ends_the_run_with_its_reason(app_server, place, request):
    *_, refused, failed = app_server.run("refuse", "diary.refuse", subject=place.subject)

    assert (refused["op"], refused["retryable"]) == ("error", False)
    assert (failed["op"], failed["error"]) == ("failed", f"{request.node.name} is closed.")


def test_a_workflow_file_gives_its_outputs(app_server):
    *_, done = app_server.run("greet", "greet-new-person", input={"person": "Ada"})

    assert done == {"op": "done", "result": {"greeting": "Hello Ada"}}


@pytest.mark.parametrize(
    ("kind", "input", "part"),
    [
        ("praise-as-an-agent", {"reviewer": "ada"}, "takes its agent from the input 'reviewer'"),
        ("greet-each", {"people": ["Ada", "Bo"]}, "has 'forEach'"),
    ],
)
def test_a_workflow_file_with_a_part_that_the_app_server_does_not_have_says_so(
    app_server, kind, input, part
):
    *_, failed = app_server.run(kind, kind, input=input)

    assert failed["op"] == "failed"
    assert part in failed["error"]
    assert "the app server cannot do that yet" in failed["error"]


@pytest.mark.parametrize(
    "part",
    [
        "a workspace class of its own",
        "an after_agent hook",
        "allow_rig",
        "browser",
        "a SandboxSecret",
    ],
)
def test_an_instruction_with_a_part_that_the_app_server_does_not_have_says_so(
    app_server, counter, part
):
    answer = app_server.take_step(
        "refuse", "probe.refuse", subject=counter.subject, input={"part": part}
    )

    assert answer["op"] == "failed"
    assert f"uses {part}, which the app server does not have" in answer["error"]
    assert "must run in web" in answer["error"]


PROMPT_QUESTION = {
    "op": "instruction",
    "name": "agent.probe.peek",
    "asks": "prompt",
    "ssh_username": "root",
}


def test_the_app_server_answers_a_question_only_at_its_own_operation(app_server, counter):
    question = PROMPT_QUESTION

    answer = app_server.take_step(
        "ask-other", "probe.recover", subject=counter.subject, input={"limit": 1}, question=question
    )

    assert (answer["op"], answer["expected"], answer["found"]) == (
        "mismatch",
        "instruction agent.probe.peek",
        "step refuse",
    )
    # The step did not run.
    assert counter.read() == 0


def test_a_prompt_cannot_ask_the_sandbox_itself(app_server, counter):
    question = PROMPT_QUESTION

    answer = app_server.take_step("peek", "probe.peek", subject=counter.subject, question=question)

    assert answer["error"]["class"] == "WorkflowError"
    assert "asks the sandbox for 'id'" in answer["error"]["message"]


def test_the_manifest_has_what_web_shows_of_an_app(app_server):
    manifest = app_server.call("GET", "/_druks/manifest").json()

    apps = {app["name"]: app for app in manifest["apps"]}
    instructions = {each["id"]: each for each in apps["probe"]["instructions"]}
    assert instructions["probe.draw"] == {
        "id": "probe.draw",
        "name": "Draw",
        "description": "",
        "timeout": 900,
        "include_plugins": True,
        "include_mcp": True,
        "skills": None,
        "secrets": [],
        "browser": None,
    }
    assert instructions["probe.describe"]["skills"] == []
    assert [each["id"] for each in apps["bulletin"]["instructions"]] == ["bulletin.draft"]
    assert instructions["probe.deploy"]["secrets"] == ["cloudflare.api_token"]
    of_files = {each["id"]: each for each in manifest["instructions"]}
    assert set(of_files) == {
        "praise-a-person.praise",
        "look-up-a-person",
        "survey-a-repo.survey",
    }
    assert of_files["look-up-a-person"]["browser"] == {"headless": False, "read_only": True}
    [service] = apps["probe"]["services"]
    assert (service["name"], service["service"], service["scopes"]) == (
        "github",
        "github",
        ["repo"],
    )
    workflows = {workflow["kind"]: workflow for workflow in apps["probe"]["workflows"]}
    assert workflows["probe.refuse"]["steps_reuse_sandbox"]
    # The script has no toolchain, because web adds that of its own version.
    assert workflows["probe.refuse"]["sandbox"] == {
        "setup": "setup.sh",
        "script": "make tools\n",
        "provider": None,
        "env": {"COLOR": "1"},
    }
    assert workflows["probe.recover"]["sandbox"] is None
    assert workflows["probe.recover"]["row"] == {
        "type": "counter",
        "label": "Counter",
        "has_owner": False,
    }
    assert workflows["probe.read_diary"]["row"] == {
        "type": "diary",
        "label": "Diary",
        "has_owner": True,
    }
    workflows = {workflow["kind"]: workflow for workflow in apps["errands"]["workflows"]}
    assert workflows["errands.read_mail"]["checked_inputs"] == {"host": "user"}
    assert workflows["errands.read_mail"]["acts_as_user"]
    assert not workflows["errands.measure"]["acts_as_user"]


def test_the_manifest_has_the_pages_of_an_app_and_the_texts_of_its_files(app_server):
    manifest = app_server.call("GET", "/_druks/manifest").json()

    apps = {app["name"]: app for app in manifest["apps"]}
    assert [(page["name"], page["parent"]) for page in apps["probe"]["pages"]] == [
        ("counters", None),
        ("counter", None),
        ("counter_state", "counter"),
    ]
    assert apps["probe"]["pages"][1]["subject_type"] == "counter"
    assert {each["id"] for each in apps["probe"]["operations"]} >= {"add_one", "announce_diary"}
    assert apps["probe"]["subject_types"] == ["connection", "counter", "diary"]
    # Only the pages of an App file need values that core sends.
    assert (apps["probe"]["has_app_file"], apps["probe"]["form_types"]) == (False, [])
    assert "gmail" in apps["errands"]["form_types"] or "user" in apps["errands"]["form_types"]
    assert apps["bulletin"]["description"].startswith("Writes a post from a brief")
    workflows = {each["kind"]: each for each in apps["bulletin"]["workflows"]}
    assert workflows["bulletin.write"]["file"]["label"]
    assert workflows["bulletin.deliver"]["file"] is None
    of_files = {each["kind"]: each for each in manifest["workflows"]}
    assert of_files["greet-new-person"]["file"]["text_outputs"] == ["greeting"]


def test_the_manifest_has_the_webhooks_of_an_app_and_none_of_druks(app_server):
    manifest = app_server.call("GET", "/_druks/manifest").json()

    apps = {app["name"]: app for app in manifest["apps"]}
    assert apps["probe"]["webhooks"] == [
        {
            "name": "probe_code.webhooks.Pings",
            "provider": "github",
            "path": "github/pings/{counter_id}/",
        }
    ]
    assert apps["bulletin"]["webhooks"] == []


LEDGER = """\
apiVersion: druks/v1
kind: App
name: ledger
description: Keeps entries.
records:
  - name: Entry
    fields:
      - {name: title, type: text, key: true}
      - {name: owner, type: user}
"""


def test_an_app_server_lists_the_changes_of_its_tables_and_makes_none(tmp_path, apps_engine):
    database_url = apps_engine.url.render_as_string(hide_password=False)
    with serve(tmp_path, database_url) as app_server:
        before = app_server.call("POST", "/_druks/tables", b'{"core_revisions": {}}')
        assert (before.status_code, before.json()["code"]) == (409, "no_files")
        assert app_server.put_files({"ledger.yaml": LEDGER}).status_code == 200

        listed = app_server.call("POST", "/_druks/tables", b'{"core_revisions": {}}')

    assert listed.status_code == 200, listed.text
    [change] = [change for change in listed.json()["changes"] if change["app"] == "ledger"]
    assert (change["table"], change["kind"]) == ("ledger_entry", "create_table")
    assert change["sql"] == [
        "CREATE TABLE ledger_entry ( id SERIAL NOT NULL, title VARCHAR NOT NULL, owner VARCHAR, "
        "PRIMARY KEY (id), UNIQUE (title) )"
    ]
    assert change["links"] == [
        {
            "column": "owner",
            "target": "accounts",
            "sql": (
                "ALTER TABLE ledger_entry ADD FOREIGN KEY(owner) REFERENCES accounts (id) "
                "ON DELETE RESTRICT"
            ),
        }
    ]
    assert "ledger_entry" not in inspect(apps_engine).get_table_names()
