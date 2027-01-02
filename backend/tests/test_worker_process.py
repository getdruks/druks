import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from druks.testing import TEST_REDIS_URL, worker_name

# web and the worker as an installation runs them: two processes of one Druks, with one
# Postgres and one Redis, and an app that Python finds as an installed package. The app
# writes what it does, and the process that did it, to the file of TWO_PROCESS_LOG.
APP = """
import json
import os

from dbos import _dbos
from druks.apps import App


class TwoProcess(App):
    name = "two_process"


def record(what: str, **facts) -> None:
    with open(os.environ["TWO_PROCESS_LOG"], "a") as log:
        log.write(json.dumps({"what": what, "pid": os.getpid(), **facts}) + "\\n")


def is_launched() -> bool:
    return bool(_dbos._dbos_global_instance)
"""
WORKFLOWS = '''
import os
from pathlib import Path

from druks.workflows import Subject, Workflow, step

from two_process.app import record


class Topic(Subject):
    @classmethod
    async def list_summaries(cls, account):
        return []


class Decide(Workflow):
    subject = Topic

    async def run_multistep(self) -> None:
        reply = await self.review()
        record("decided", run=self.workflow_id, action=reply.action)


class NotReady(Exception):
    """An error that only a process with this app can unpickle."""


class Prepare(Workflow):
    subject = Topic

    @step
    async def fetch(self) -> str:
        record("fetched", topic=self._subject["id"])
        return "fetched"

    @step
    async def publish(self, page: str) -> None:
        marker = Path(os.environ["TWO_PROCESS_LOG"]).with_name(self._subject["id"])
        if not marker.exists():
            marker.touch()
            raise NotReady("The page is not ready.")
        record("published", run=self.workflow_id, page=page)

    async def run_multistep(self) -> None:
        await self.publish(await self.fetch())


class Listen(Workflow):
    """Starts from a signal."""

    async def run_multistep(self, note: str) -> None:
        record("listened", run=self.workflow_id, note=note)


class Reorder(Workflow):
    """Runs its two steps in the other order once the file ``reordered`` is there."""

    subject = Topic

    @step
    async def plan(self) -> None:
        record("planned", run=self.workflow_id)

    @step
    async def build(self) -> None:
        record("built", run=self.workflow_id)

    async def run_multistep(self) -> None:
        steps = [self.plan, self.build]
        if Path(os.environ["TWO_PROCESS_LOG"]).with_name("reordered").exists():
            steps.reverse()
        for each in steps:
            await each()
        await self.review()


class Tick(Workflow):
    every = "0 0 1 1 *"

    async def run(self) -> None:
        record("ticked", run=self.workflow_id)
'''
ROUTES = """
import asyncio
import os

from fastapi import APIRouter

from druks.durable import engine

from two_process.app import is_launched, record
from two_process.workflows import Decide, Prepare, Reorder, Topic

router = APIRouter()


@router.get("/process")
async def get_process() -> dict:
    return {"pid": os.getpid(), "is_launched": is_launched()}


@engine.step(name="two_process.post_note")
async def post_note(body: str) -> None:
    record("noted", body=body)


@router.post("/notes/{body}", status_code=204)
async def start_note(body: str) -> None:
    await engine.start_workflow(post_note, body)


@router.post("/decide/{topic}")
async def decide(topic: str) -> str:
    return await Decide.start(subject=Topic(id=topic))


@router.post("/prepare/{topic}")
async def prepare(topic: str) -> str:
    return await Prepare.start(subject=Topic(id=topic))


@router.post("/reorder/{topic}")
async def reorder(topic: str) -> str:
    return await Reorder.start(subject=Topic(id=topic))


@router.post("/greet", tags=["agent"], operation_id="greet")
async def greet(name: str) -> dict:
    \"\"\"Greet a person by name.\"\"\"
    return {"greeting": f"Hello, {name}", "pid": os.getpid()}


@router.post("/hang")
async def hang() -> None:
    record("hanging")
    await asyncio.sleep(60)
"""
WEBHOOKS = """
from druks.webhooks import Webhook, WebhookEvent

from two_process.app import record


class NoteKept(WebhookEvent):
    name = "two_process.note_kept"

    note: str


class Notes(Webhook):
    provider = "two_process"
    category = "notes"

    async def request_is_authentic(self) -> bool:
        return True

    def get_action(self) -> str:
        return "note"

    def get_delivery_key(self) -> str | None:
        return self.request.headers["x-delivery"]

    async def on_note(self) -> dict:
        record("noted", body=(await self.request.body()).decode())
        await NoteKept(note=(await self.request.json())["note"]).publish()
        return {"accepted": True}
"""
SUBSCRIBERS = """
import asyncio
import os
from pathlib import Path

from druks.db import db_session
from druks.durable import constants
from druks.signals import subscribe
from sqlalchemy import text

from two_process.app import record
from two_process.workflows import Listen

constants.SIGNAL_RETRY_SECONDS = 0.05


@subscribe("two_process.note_kept")
async def note_was_kept(*, note: str) -> None:
    if note == "fails":
        raise RuntimeError("down")
    if note == "holds":
        marker = Path(os.environ["TWO_PROCESS_LOG"]).with_name(note)
        # A subscriber that calls a provider while its transaction is open.
        await db_session().execute(text("SELECT 1"))
        record("held", note=note)
        while not marker.exists():
            await asyncio.sleep(0.1)
    record("heard", note=note)
    await Listen.start(subject=None, note=note)
"""
# The files of the first release.
FILES = {
    "ask-a-person": """
inputs:
  - {name: topic, type: text}
steps:
  - {name: confirm, ask: [topic]}
""",
    "call-a-person": """
inputs:
  - {name: topic, type: text}
steps:
  - {name: ask, uses: ask-a-person}
""",
    "keep-a-note": """
inputs:
  - {name: body, type: text}
outputs:
  - {name: note, type: text}
steps:
  - name: write
    outputs:
      - {name: note, type: text, value: "{{ workflow.body }}, kept"}
""",
}
APP_FILE = """apiVersion: druks/v1
kind: App
name: reading_list
icon: book
description: The books to read.
records:
  - name: Book
    fields:
      - {name: code, type: slug, key: true}
      - {name: title, type: text}
workflows:
  - name: pick
    runs: {onDemand: true}
    inputs:
      - {name: topic, type: text}
    steps:
      - {name: confirm, ask: [topic]}
"""
TIDY_FILE = """apiVersion: druks/v1
kind: Workflow
name: tidy-each-year
runs: {onSchedule: "15 4 1 3 *"}
steps:
  - {name: tidy, run: "true"}
"""
PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DATABASE = worker_name("druks_worker_process_test")
DRUKS = str(Path(sys.executable).with_name("druks"))
# The edge names the person in this header. The first person is the admin.
IDENTITY = "X-Person"
ADMIN, MEMBER = {IDENTITY: "admin@example.com"}, {IDENTITY: "member@example.com"}


def wait_for(read: Callable, *, seconds: float = 30):
    """The first true answer of ``read``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if answer := read():
            return answer
        time.sleep(0.1)
    raise AssertionError(f"{read} gave no answer in {seconds} seconds")


def start(stack: ExitStack, folder: Path, env: dict, *command: str) -> subprocess.Popen:
    log = stack.enter_context((folder / f"{Path(command[0]).name}.log").open("a"))
    process = subprocess.Popen(command, env=env, cwd=folder, stdout=log, stderr=log)
    stack.callback(process.wait, timeout=20)
    stack.callback(process.terminate)
    return process


@pytest.fixture
def druks_redis() -> None:
    """Redis holds the address of the worker, so no test clears it."""


@pytest.fixture(scope="module")
def installation(tmp_path_factory) -> Iterator[SimpleNamespace]:
    folder = tmp_path_factory.mktemp("two_processes")
    package = folder / "packages" / "two_process"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "app.py").write_text(APP)
    (package / "workflows.py").write_text(WORKFLOWS)
    (package / "routes.py").write_text(ROUTES)
    (package / "webhooks.py").write_text(WEBHOOKS)
    (package / "subscribers.py").write_text(SUBSCRIBERS)
    metadata = folder / "packages" / "two_process-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Metadata-Version: 2.1\nName: two_process\nVersion: 1.0\n")
    (metadata / "entry_points.txt").write_text(
        "[druks.apps]\ntwo_process = two_process.app:TwoProcess\n"
    )
    (folder / "druks.toml").write_text(f'[identity]\nmode = "header"\nheader = "{IDENTITY}"\n')
    manifests = folder / "data" / "manifests"
    manifests.mkdir(parents=True)
    for name, body in FILES.items():
        header = f"apiVersion: druks/v1\nkind: Workflow\nname: {name}"
        (manifests / f"{name}.yaml").write_text(f"{header}\nruns: {{onDemand: true}}{body}")
    (manifests / "reading-list.yaml").write_text(APP_FILE)
    with psycopg.connect(f"{PG_BASE}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {DATABASE}")
    database_url = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DATABASE}"
    env = {name: value for name, value in os.environ.items() if name != "DRUKS_ROLE"} | {
        "DRUKS_CONFIG": str(folder / "druks.toml"),
        "DRUKS_DATABASE_URL": database_url,
        "DRUKS_REDIS_URL": TEST_REDIS_URL,
        "DRUKS_DATA_DIR": str(folder / "data"),
        "DRUKS_LOG_LEVEL": "INFO",
        "PYTHONPATH": str(folder / "packages"),
        "TWO_PROCESS_LOG": str(folder / "done.jsonl"),
        # A burst of a few deliveries can then need more connections than the worker has.
        "DRUKS_DATABASE_POOL_SIZE": "6",
        "DRUKS_DATABASE_MAX_OVERFLOW": "4",
    }
    migrated = subprocess.run([DRUKS, "init-db"], env=env, cwd=folder, capture_output=True)
    assert migrated.returncode == 0, migrated.stderr.decode()

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    with ExitStack() as stack:
        uvicorn = str(Path(sys.executable).with_name("uvicorn"))
        serve = (uvicorn, "druks.api.server:app", "--port", str(port))
        web = start(stack, folder, env, *serve)
        client = stack.enter_context(
            httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=ADMIN, timeout=30)
        )

        def is_up() -> bool:
            assert web.poll() is None, (folder / "uvicorn.log").read_text()
            try:
                return client.get("/health").is_success
            except httpx.TransportError:
                return False

        def is_worker_live() -> bool:
            assert worker.poll() is None, (folder / "druks.log").read_text()
            return client.get("/api/apps/two_process/process").is_success

        def read(run_id: str) -> dict:
            response = client.get(f"/api/runs/{run_id}")
            # The worker makes the row of a scheduled run when it starts the run.
            if response.status_code == 404:
                return {"state": None}
            assert response.status_code == 200, response.text
            return response.json()["run"]

        def list_done(what: str) -> list[dict]:
            log = folder / "done.jsonl"
            lines = log.read_text().splitlines() if log.exists() else []
            return [line for line in map(json.loads, lines) if line["what"] == what]

        def wait_for_state(run_id: str, state: str) -> dict:
            return wait_for(lambda: (run := read(run_id))["state"] == state and run)

        def select(statement: str, *values: object) -> list[tuple]:
            with psycopg.connect(f"{PG_BASE}/{DATABASE}") as connection:
                return connection.execute(statement, values).fetchall()

        def stop_worker(*, at_once: bool = False) -> None:
            if at_once:
                worker.kill()
            else:
                worker.terminate()
            worker.wait(timeout=20)

        def start_worker() -> None:
            nonlocal worker
            worker = start(stack, folder, env, DRUKS, "worker")
            running.worker = worker.pid
            wait_for(is_worker_live, seconds=60)

        def restart_both_at_once() -> None:
            nonlocal web, worker
            for process in (web, worker):
                process.terminate()
            for process in (web, worker):
                process.wait(timeout=20)
            web = start(stack, folder, env, *serve)
            worker = start(stack, folder, env, DRUKS, "worker")
            running.web, running.worker = web.pid, worker.pid
            wait_for(is_up, seconds=60)
            wait_for(is_worker_live, seconds=60)

        def count_releases() -> tuple[int, int]:
            """How often the installation moved to a release, and how many releases it has."""
            [counts] = select(
                "SELECT generation, (SELECT count(*) FROM releases) FROM installation"
            )
            return counts

        def run(*command: str) -> str:
            """Run a program beside the two processes, and return what it prints."""
            done = subprocess.run(command, env=env, cwd=folder, capture_output=True, text=True)
            assert done.returncode == 0, done.stderr
            return done.stdout

        def save(text: str) -> dict:
            """Save a Workflow file, as the editor does."""
            [name] = [line[6:] for line in text.splitlines() if line.startswith("name: ")]
            opened = client.get(f"/api/workflows/files/{name}.yaml")
            if opened.status_code == 404:
                saved = client.post("/api/workflows/files", json={"text": text})
            else:
                changed_at = opened.raise_for_status().json()["changedAt"]
                saved = client.put(
                    f"/api/workflows/files/{name}.yaml",
                    json={"text": text, "changedAt": changed_at},
                )
            assert saved.is_success, saved.text
            return saved.json()

        def remove(name: str) -> None:
            client.delete(f"/api/workflows/files/{name}.yaml").raise_for_status()

        def start_file(name: str, **inputs: str) -> str:
            started = client.post(f"/api/workflows/{name}/start", json=inputs)
            assert started.status_code == 202, started.text
            return started.json()["id"]

        def approve(run_id: str) -> None:
            answered = client.post(f"/api/runs/{run_id}/resume", json={"control": "continue"})
            assert answered.status_code == 204, answered.text

        def read_result(run_id: str) -> dict:
            [[result]] = select("SELECT result FROM durable_runs WHERE id = %s", run_id)
            return result

        def read_schedules() -> dict[str, str]:
            return dict(select("SELECT schedule_name, schedule FROM dbos.workflow_schedules"))

        def wait_for_calls(run_id: str, kind: str, count: int) -> list[str]:
            """The runs of ``kind`` that the run started, once there are ``count``."""

            def list_calls() -> list[str] | None:
                rows = select(
                    "SELECT child_workflow_id FROM dbos.operation_outputs "
                    "WHERE workflow_uuid = %s AND function_name = %s ORDER BY function_id",
                    run_id,
                    kind,
                )
                return [row[0] for row in rows] if len(rows) == count else None

            return wait_for(list_calls)

        wait_for(is_up, seconds=60)
        # ``druks init-db`` made the first release, which each read needs, and web made no other.
        assert count_releases() == (1, 1)
        worker = start(stack, folder, env, DRUKS, "worker")
        wait_for(is_worker_live, seconds=60)
        running = SimpleNamespace(
            folder=folder,
            client=client,
            web=web.pid,
            worker=worker.pid,
            read=read,
            list_done=list_done,
            wait_for_state=wait_for_state,
            select=select,
            env=env,
            stop_worker=stop_worker,
            start_worker=start_worker,
            restart_both_at_once=restart_both_at_once,
            count_releases=count_releases,
            run=run,
            save=save,
            remove=remove,
            start_file=start_file,
            approve=approve,
            read_result=read_result,
            read_schedules=read_schedules,
            wait_for_calls=wait_for_calls,
        )
        try:
            yield running
        finally:
            # pytest shows them only for a test that fails.
            for name in ("uvicorn", "druks"):
                print((folder / f"{name}.log").read_text())


def test_web_and_the_worker_read_one_release(installation):
    assert installation.count_releases() == (1, 1)


def test_the_worker_starts_a_run_and_takes_its_answer(installation):
    client = installation.client
    run_id = client.post("/api/apps/two_process/decide/first").raise_for_status().json()
    parked = installation.wait_for_state(run_id, "parked")
    assert parked["inputRequest"]["presentation"] == "in_app"
    answered = client.post(f"/api/runs/{run_id}/resume", json={"control": "approve"})

    assert answered.status_code == 204, answered.text
    installation.wait_for_state(run_id, "finished")
    assert installation.list_done("decided") == [
        {"what": "decided", "pid": installation.worker, "run": run_id, "action": "approve"}
    ]
    assert client.get("/api/apps/two_process/process").json() == {
        "pid": installation.worker,
        "is_launched": True,
    }


def test_web_cancels_a_run_that_the_worker_holds(installation):
    client = installation.client
    run_id = client.post("/api/apps/two_process/decide/second").raise_for_status().json()
    installation.wait_for_state(run_id, "parked")

    response = client.post(f"/api/runs/{run_id}/cancel", json={"reason": "Not needed."})

    assert response.json()["result"] == "cancelled", response.text
    run = installation.read(run_id)
    assert (run["state"], run["failure"]) == ("cancelled", "Not needed.")
    late = client.post(f"/api/runs/{run_id}/resume", json={"control": "approve"})
    assert late.status_code == 409


def test_web_cancels_a_run_and_each_run_that_it_called(installation):
    client = installation.client
    started = client.post("/api/workflows/call-a-person/start", json={"topic": "A name"})
    assert started.status_code == 202, started.text
    caller_id = started.json()["id"]
    [(called_id,)] = wait_for(
        lambda: installation.select(
            "SELECT id FROM durable_runs WHERE kind = 'ask-a-person' AND input_gate IS NOT NULL"
        )
    )

    response = client.post(f"/api/runs/{caller_id}/cancel", json={"reason": "Not needed."})

    assert response.status_code == 200, response.text
    for run_id in (caller_id, called_id):
        run = installation.read(run_id)
        assert (run["state"], run["failure"]) == ("cancelled", "Not needed.")


def test_web_shows_what_a_run_took_and_gave(installation):
    client = installation.client
    started = client.post("/api/workflows/keep-a-note/start", json={"body": "A plan"})
    assert started.status_code == 202, started.text
    run_id = started.json()["id"]
    installation.wait_for_state(run_id, "finished")

    run = client.get(f"/api/runs/{run_id}")
    workflow = client.get("/api/workflows/keep-a-note")

    for page in (run, workflow):
        assert page.status_code == 200, page.text
    assert "A plan, kept" in run.text
    assert "A plan" in workflow.text


def test_the_worker_runs_what_web_starts_at_once(installation):
    response = installation.client.post("/api/apps/two_process/notes/hello")

    assert response.status_code == 204, response.text
    assert wait_for(lambda: installation.list_done("noted")) == [
        {"what": "noted", "pid": installation.worker, "body": "hello"}
    ]


def test_web_answers_a_webhook_and_the_worker_runs_its_subscribers_once(installation):
    client = installation.client
    hook = {"url": "/_external/two_process/notes/", "headers": {"X-Delivery": "first"}}

    first = client.post(**hook, json={"note": "kept"})
    duplicate = client.post(**hook, json={"note": "kept"})

    assert first.json() == {"accepted": True}
    assert duplicate.json() == {"accepted": False, "duplicate": True}
    [listened] = wait_for(lambda: installation.list_done("listened"))
    assert (listened["pid"], listened["note"]) == (installation.worker, "kept")
    installation.wait_for_state(listened["run"], "finished")
    assert installation.list_done("heard") == [
        {"what": "heard", "pid": installation.worker, "note": "kept"}
    ]
    assert installation.select(
        "SELECT workflow_uuid, status FROM dbos.workflow_status "
        "WHERE name = 'signals.deliver' AND workflow_uuid LIKE '%%two_process:first%%'",
    ) == [("signals.deliver:two_process:first:0001", "SUCCESS")]


def test_a_second_delivery_runs_no_signal_again_that_failed(installation):
    client = installation.client
    hook = {
        "url": "/_external/two_process/notes/",
        "headers": {"X-Delivery": "again"},
        "json": {"note": "fails"},
    }

    def list_statuses() -> list[str]:
        rows = installation.select(
            "SELECT status FROM dbos.workflow_status "
            "WHERE queue_partition_key = 'two_process:again' ORDER BY created_at"
        )
        return [status for (status,) in rows]

    assert client.post(**hook).json() == {"accepted": True}
    wait_for(lambda: list_statuses() == ["ERROR"])

    assert client.post(**hook).json() == {"accepted": False, "duplicate": True}

    assert list_statuses() == ["ERROR"]
    handled = [line for line in installation.list_done("noted") if "fails" in line["body"]]
    assert len(handled) == 1


def test_a_burst_of_slow_deliveries_leaves_connections_to_the_runs(installation):
    """More deliveries than the pool of the worker has connections, each of which holds one."""
    client = installation.client

    def post(number: int) -> int:
        return client.post(
            "/_external/two_process/notes/",
            headers={"X-Delivery": f"burst-{number}"},
            json={"note": "holds"},
        ).status_code

    try:
        with ThreadPoolExecutor(4) as pool:
            assert set(pool.map(post, range(20))) == {200}
        wait_for(lambda: len(installation.list_done("held")) >= 3)
        # A step waits 5 seconds for a connection, and then its run fails.
        started = [
            client.post("/api/workflows/keep-a-note/start", json={"body": f"{number}"})
            for number in range(4)
        ]
        for run in started:
            assert run.status_code == 202, run.text
            installation.wait_for_state(run.json()["id"], "finished")
        # Half of the 6 connections that the pool keeps.
        assert len(installation.list_done("held")) == 3
    finally:
        installation.folder.joinpath("holds").touch()
    wait_for(
        lambda: (
            installation.select(
                "SELECT count(*) FROM dbos.workflow_status "
                "WHERE queue_partition_key LIKE 'two_process:burst-%%' AND status = 'SUCCESS'"
            )
            == [(20,)]
        ),
        seconds=60,
    )


def test_web_retries_a_run_from_the_step_that_failed(installation):
    client = installation.client
    first_id = client.post("/api/apps/two_process/prepare/page").raise_for_status().json()
    failed = installation.wait_for_state(first_id, "failed")
    assert failed["failure"] == "The page is not ready."

    response = client.post(f"/api/runs/{first_id}/retry")

    assert response.status_code == 200, response.text
    retry_id = response.json()["run"]
    installation.wait_for_state(retry_id, "finished")
    assert installation.list_done("published") == [
        {"what": "published", "pid": installation.worker, "run": retry_id, "page": "fetched"}
    ]
    # The retry keeps the result of the step that finished.
    assert len(installation.list_done("fetched")) == 1


def test_web_retries_a_run_that_failed_and_recorded_no_reason(installation):
    client = installation.client
    first_id = client.post("/api/apps/two_process/prepare/silent").raise_for_status().json()
    installation.wait_for_state(first_id, "failed")
    # A worker that stops hard at the end of a run leaves such a row.
    installation.select(
        "UPDATE durable_runs SET failure = NULL, failure_kind = NULL WHERE id = %s RETURNING id",
        first_id,
    )

    response = client.post(f"/api/runs/{first_id}/retry")

    assert response.status_code == 200, response.text
    installation.wait_for_state(response.json()["run"], "finished")


def test_the_worker_runs_the_schedule_that_web_changes(installation):
    client, kind = installation.client, "two_process.tick"

    def set_schedule(**changes) -> None:
        response = client.patch("/api/settings/apps", json={"workflowSettings": {kind: changes}})
        assert response.status_code == 200, response.text

    # The worker makes the schedule when it starts. Run now fires it once.
    assert not installation.list_done("ticked")
    fired = wait_for(
        lambda: (
            (response := client.post(f"/api/dashboard/schedules/{kind}/run")).is_success
            and response.json()["run"]
        )
    )
    installation.wait_for_state(fired, "finished")

    # DBOS reads a sixth field as seconds.
    set_schedule(schedule="* * * * * *")
    ticks = wait_for(lambda: (done := installation.list_done("ticked"))[2:] and done)
    set_schedule(schedule_enabled=False)

    assert {tick["pid"] for tick in ticks} == {installation.worker}
    assert ticks[0]["run"] == fired
    rows = client.get("/api/dashboard/schedules").json()["rows"]
    assert [row["enabled"] for row in rows if row["kind"] == kind] == [False]


def test_web_changes_the_schedule_of_a_file_that_someone_just_saved(installation):
    client, name = installation.client, "sweep-the-yard"
    generation, releases = installation.count_releases()
    installation.save(TIDY_FILE.replace("tidy-each-year", name))
    wait_for(lambda: installation.read_schedules().get(name) == "15 4 1 3 *")

    for path in (f"/api/workflows/{name}", "/api/workflows"):
        assert name in client.get(path).raise_for_status().text
    for kind in (name, "two_process.tick"):
        changes = {"workflowSettings": {kind: {"schedule": "0 0 2 1 *"}}}
        client.patch("/api/settings/apps", json=changes).raise_for_status()
        wait_for(lambda kind=kind: installation.read_schedules()[kind] == "0 0 2 1 *")
    assert installation.count_releases() == (generation + 1, releases + 1)


def test_web_and_a_worker_that_start_at_once_make_one_release(installation):
    client, name = installation.client, "count-the-stars"
    generation, releases = installation.count_releases()
    installation.save(TIDY_FILE.replace("tidy-each-year", name))

    installation.restart_both_at_once()

    # The worker applies its schedules after it installed what it loaded.
    installation.wait_for_state(
        client.post("/api/apps/two_process/prepare/after-the-start").raise_for_status().json(),
        "failed",
    )
    assert name in installation.read_schedules()
    assert installation.count_releases() == (generation + 1, releases + 1)
    assert client.get(f"/api/workflows/{name}").status_code == 200


def note_file(name: str, note: str, runs: str = "onDemand: true") -> str:
    """A Workflow file whose run gives ``note``."""
    return f"""apiVersion: druks/v1
kind: Workflow
name: {name}
runs: {{{runs}}}
outputs:
  - {{name: note}}
steps:
  - name: write
    outputs:
      - {{name: note, type: text, value: "{note}"}}
"""


def confirm_file(name: str, note: str) -> str:
    """A Workflow file whose run asks a person and then gives ``note``."""
    return f"""apiVersion: druks/v1
kind: Workflow
name: {name}
runs: {{onDemand: true}}
inputs:
  - {{name: topic, type: text}}
outputs:
  - {{name: note}}
steps:
  - {{name: confirm, ask: [topic]}}
  - name: write
    outputs:
      - {{name: note, type: text, value: "{note}"}}
"""


def test_each_start_after_a_save_runs_the_saved_file_with_no_restart(installation):
    client, name = installation.client, "say-what-is-new"
    processes = installation.web, installation.worker

    # The saves and the starts follow one another with no wait.
    started = []
    for note in ("first", "second", "third"):
        saved = installation.save(note_file(name, note))
        assert saved == {"file": f"{name}.yaml", "earlierRuns": 0}
        assert client.get(f"/api/workflows/{name}").json()["state"] == "loaded"
        started.append(installation.start_file(name))

    notes = []
    for run_id in started:
        installation.wait_for_state(run_id, "finished")
        notes.append(installation.read_result(run_id))
    assert notes == [{"note": "first"}, {"note": "second"}, {"note": "third"}]
    assert (installation.web, installation.worker) == processes
    installation.remove(name)
    assert client.post(f"/api/workflows/{name}/start", json={}).status_code == 404


@pytest.mark.parametrize("has_restart", [False, True])
def test_a_run_that_waits_across_a_save_finishes_on_the_file_that_it_started_on(
    installation, has_restart
):
    client, name = installation.client, f"confirm-the-news-{str(has_restart).lower()}"
    caller = f"call-the-news-{str(has_restart).lower()}"
    installation.save(confirm_file(name, "the first file"))
    # The second call starts after the save, and takes the file of its caller too.
    installation.save(
        f"""apiVersion: druks/v1
kind: Workflow
name: {caller}
runs: {{onDemand: true}}
inputs:
  - {{name: topic, type: text}}
steps:
  - {{name: first, uses: {name}}}
  - {{name: second, uses: {name}}}
"""
    )
    direct = installation.start_file(name, topic="Rain")
    calling = installation.start_file(caller, topic="Snow")
    [called] = installation.wait_for_calls(calling, name, 1)
    for run_id in (direct, called):
        installation.wait_for_state(run_id, "parked")

    saved = installation.save(confirm_file(name, "the second file"))

    # The file of the caller did not change.
    assert saved["earlierRuns"] == 2
    if has_restart:
        installation.stop_worker()
        installation.start_worker()
    newer = installation.start_file(name, topic="Sun")
    installation.wait_for_state(newer, "parked")
    for run_id in (direct, called, newer):
        installation.approve(run_id)
    second = installation.wait_for_calls(calling, name, 2)[1]
    installation.wait_for_state(second, "parked")
    installation.approve(second)

    for run_id, note in (
        (direct, "the first file"),
        (called, "the first file"),
        (second, "the first file"),
        (newer, "the second file"),
    ):
        installation.wait_for_state(run_id, "finished")
        assert installation.read_result(run_id) == {"note": note}
    installation.wait_for_state(calling, "finished")
    assert client.get(f"/api/runs/{direct}").json()["canContinue"] is False


def test_a_person_continues_a_waiting_run_on_the_saved_file(installation):
    client, name = installation.client, "confirm-the-plan"
    installation.save(confirm_file(name, "the first file"))
    waiting = installation.start_file(name, topic="Rain")
    installation.wait_for_state(waiting, "parked")
    assert client.get(f"/api/runs/{waiting}").json()["canContinue"] is False
    installation.save(confirm_file(name, "the second file"))
    assert client.get(f"/api/runs/{waiting}").json()["canContinue"] is True

    answer = client.post(f"/api/runs/{waiting}/continue").raise_for_status().json()

    installation.wait_for_state(waiting, "cancelled")
    installation.wait_for_state(answer["run"], "parked")
    installation.approve(answer["run"])
    installation.wait_for_state(answer["run"], "finished")
    assert installation.read_result(answer["run"]) == {"note": "the second file"}


# An install whose transaction ends with a rollback, after it sent its notification.
ROLLED_BACK = """
import asyncio
import sys

from druks.catalog.enums import MadeWith
from druks.catalog.files import FileSet, SourceFile
from druks.catalog.models import Release
from druks.database import session_scope
from druks.manifests.commands import open_database
from druks.settings import configure_settings, load_settings


async def main():
    name, text = sys.argv[1:]
    configure_settings(load_settings())
    async with open_database():
        async with session_scope() as session:
            parent = await FileSet.current(session)
            files = parent.put([SourceFile("Workflow", name, f"{name}.yaml", text)])
            await Release.install(
                session, files, parent=parent.release_id, made_with=MadeWith.CLI
            )
            await session.rollback()


asyncio.run(main())
"""


def test_an_install_that_rolls_back_moves_no_process(installation):
    client, name = installation.client, "never-installed"
    before = installation.count_releases()
    generation = client.get("/health").headers["X-Druks-Release"]
    assert int(generation) == before[0]

    installation.run(
        sys.executable, "-c", ROLLED_BACK, name, TIDY_FILE.replace("tidy-each-year", name)
    )

    time.sleep(1)
    assert installation.count_releases() == before
    assert client.get("/health").headers["X-Druks-Release"] == generation
    assert client.get(f"/api/workflows/{name}").status_code == 404
    assert name not in installation.read_schedules()


def test_a_process_that_missed_the_notification_finds_the_release(installation):
    client, name = installation.client, "found-after-a-loss"
    (installation.folder / f"{name}.yaml").write_text(TIDY_FILE.replace("tidy-each-year", name))
    processes = installation.web, installation.worker
    for pid in processes:
        os.kill(pid, signal.SIGSTOP)
    try:
        # Nothing listens while the command installs the file.
        ended = installation.select(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND query LIKE 'LISTEN druks_release%%'"
        )
        assert len(ended) == 2
        installation.run(DRUKS, "apps", "install", str(installation.folder / f"{name}.yaml"))
    finally:
        for pid in processes:
            os.kill(pid, signal.SIGCONT)

    wait_for(lambda: client.get(f"/api/workflows/{name}").is_success)
    wait_for(lambda: name in installation.read_schedules())
    assert client.get("/health").headers["X-Druks-Release"] == str(installation.count_releases()[0])


def test_each_tick_runs_the_current_file_once_and_none_runs_a_removed_one(installation):
    client, name = installation.client, "note-each-second"

    def set_schedule(**changes) -> None:
        response = client.patch("/api/settings/apps", json={"workflowSettings": {name: changes}})
        assert response.status_code == 200, response.text

    def list_notes() -> list[str]:
        rows = installation.select(
            "SELECT result FROM durable_runs WHERE kind = %s AND result IS NOT NULL ORDER BY id",
            name,
        )
        return [row[0]["note"] for row in rows]

    installation.save(note_file(name, "first", 'onSchedule: "15 4 1 3 *"'))
    # DBOS reads a sixth field as seconds.
    set_schedule(schedule="* * * * * *")
    wait_for(lambda: len(list_notes()) >= 2)
    installation.save(note_file(name, "second", 'onSchedule: "15 4 1 3 *"'))
    wait_for(lambda: list_notes().count("second") >= 2)
    # The cadence of the admin stays after a save, and no tick went back to the first file.
    assert installation.read_schedules()[name] == "* * * * * *"
    notes = list_notes()
    assert notes == sorted(notes)

    installation.remove(name)
    wait_for(lambda: name not in installation.read_schedules())
    # DBOS can fire once more before it sees that the schedule is gone. Such a tick runs nothing.
    time.sleep(1)
    ended = len(list_notes())
    time.sleep(2.5)
    assert len(list_notes()) == ended


def test_an_event_starts_a_file_that_someone_just_saved(installation):
    client, name = installation.client, "hear-a-note"

    def post_note(note: str) -> None:
        client.post(
            "/_external/two_process/notes/", json={"note": note}, headers={"x-delivery": note}
        ).raise_for_status()

    def list_notes() -> list[str]:
        rows = installation.select(
            "SELECT result FROM durable_runs WHERE kind = %s AND result IS NOT NULL ORDER BY id",
            name,
        )
        return [row[0]["note"] for row in rows]

    runs = "onEvent: {two_process.note_kept: {}}"
    installation.save(note_file(name, "first", runs))
    post_note("starts-the-first")
    wait_for(lambda: list_notes() == ["first"])
    installation.save(note_file(name, "second", runs))
    post_note("starts-the-second")
    wait_for(lambda: list_notes() == ["first", "second"])
    installation.remove(name)
    post_note("starts-nothing")
    wait_for(
        lambda: [
            each for each in installation.list_done("heard") if each["note"] == "starts-nothing"
        ]
    )

    assert list_notes() == ["first", "second"]
