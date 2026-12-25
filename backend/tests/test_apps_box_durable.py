"""Runs of the workflows of an apps box: DBOS runs them here, and a real box their steps."""

# A test takes a fixture of test_apps_box as a parameter of the same name.
# ruff: noqa: F811

import asyncio
import json
import os
import subprocess
import sys
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import psycopg
import pytest
from blinker import signal
from conftest import (
    PINNED,
    answering,
    connect_provider,
    connect_service,
    fake_hosts,
    snapshot_apps,
)
from dbos import DBOS
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api import runs
from druks.apps_box import client as box_client
from druks.apps_box import steps
from druks.apps_box.apps import declare_apps
from druks.apps_box.client import BoxClient
from druks.chat.workflows import ImproveInstructions
from druks.database import configure_session, get_session, session_scope
from druks.durable import AgentCall, Run, RunState
from druks.durable.engine import (
    configure_engine,
    get_dbos_client,
    init_dbos,
    launch,
    shutdown,
)
from druks.durable.enums import AgentCallStatus
from druks.durable.exceptions import WorkflowError
from druks.durable.models import Artifact
from druks.events.models import Event
from druks.files import File
from druks.files.models import FileRecord
from druks.harnesses.config import get_config
from druks.harnesses.exceptions import HarnessTimeoutError
from druks.harnesses.providers import AnthropicProvider
from druks.notifications.models import Notification
from druks.notifications.services import validate_in_app_answer
from druks.registry import (
    app_registry,
    get_app,
    get_instruction,
    get_workflow,
    instruction_registry,
    service_registry,
    workflow_registry,
)
from druks.sandbox.layout import get_repo_root
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.cloudflare import Cloudflare
from druks.services.github import Github
from druks.services.routes import set_connection_apps
from druks.settings import Settings, Urls, configure_settings, get_settings
from druks.testing import init_db, worker_name
from druks.user_settings.models import SettingsOverride
from druks.workflows import register_workflows
from druks.workspaces import RepoWorkspace
from sqlalchemy import NullPool, create_engine, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from test_apps_box import (  # noqa: F401 — the fixtures of the box
    FILES,
    SECRET,
    apps_engine,
    box,
    counter,
    errand,
    get_free_port,
    place,
    post,
    receiver,
    serve,
    write_probe,
)

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_apps_box_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture(scope="module", autouse=True)
async def engine(box, tmp_path_factory):
    """A launched engine on a database of its own, with the workflows of ``box``."""
    original_settings = get_settings()
    found = [
        (registry, dict(registry._items))
        for registry in (
            app_registry,
            workflow_registry,
            instruction_registry,
        )
    ]
    restore_apps = snapshot_apps()
    with psycopg.connect(f"{PG_BASE}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {DB}")
    schema_engine = create_engine(URL)
    init_db(schema_engine)
    schema_engine.dispose()
    engine = create_async_engine(URL, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)
    configure_settings(
        Settings(  # pyright: ignore[reportCallIssue]
            database_url=URL,
            data_dir=tmp_path_factory.mktemp("data"),
            urls=Urls(mcp_url="https://druks.example/mcp"),
        )
    )
    get_dbos_client.cache_clear()
    async with session_scope(engine) as session:
        session.add(Account(username="op@example.com", is_default=True, timezone="Asia/Kolkata"))
        await session.flush()
        await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "token"}})
    init_dbos()
    await launch()
    # The files of the box use Gmail and Postiz, which no other app of the suite loads.
    services = dict(service_registry._items)
    service_registry.register(import_module("druks.services.gmail").Gmail)
    service_registry.register(import_module("druks.services.postiz").Postiz)
    # The process of the tests has the proof app installed, and the box serves it too.
    app_registry._items.pop("field_notes", None)
    client = BoxClient(box.url, release="r1", secret=SECRET)
    declare_apps(client, box.call("GET", "/_druks/manifest").json())
    # The box can come after the launch.
    register_workflows()
    try:
        yield engine
    finally:
        shutdown()
        await engine.dispose()
        configure_settings(original_settings)
        for registry, items in found:
            registry._items.clear()
            registry._items.update(items)
        restore_apps()
        service_registry._items.clear()
        service_registry._items.update(services)
        for name in [name for name in sys.modules if name.startswith("druks_box_")]:
            del sys.modules[name]


async def start(engine, kind: str, subject: dict | None = None, **input_) -> str:
    async with session_scope(engine):
        return await get_workflow(kind)._start(
            input_, subject=subject, subject_key="key", account_id=None
        )


async def wait_for(engine, run_id: str, *states: RunState) -> Run:
    async with asyncio.timeout(30):
        while True:
            async with get_session(engine) as session:
                run = await session.get(Run, run_id)
            if run and run.state in states:
                return run
            await asyncio.sleep(0.05)


async def run_to_end(engine, kind: str, subject: dict | None = None, **input_) -> Run:
    run_id = await start(engine, kind, subject, **input_)
    return await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)


async def retry(engine, run: Run) -> Run:
    async with get_session(engine) as session:
        run_id = await (await session.get(Run, run.id)).retry()
    return await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)


async def restart() -> None:
    """Restart web, as DBOS sees it."""
    shutdown()
    init_dbos()
    await launch()


def hang_once(answer) -> tuple[AsyncMock, asyncio.Event]:
    """``answer``, whose first call never ends, and the event that this call started."""
    is_working = asyncio.Event()

    async def hang(*args, **kwargs):
        if not is_working.is_set():
            is_working.set()
            await asyncio.Event().wait()
        return await answer(*args, **kwargs)

    return AsyncMock(side_effect=hang), is_working


async def list_events(engine, run_id: str) -> dict[str, dict]:
    async with get_session(engine) as session:
        events = await session.scalars(
            select(Event).where(Event.payload["run"].as_string() == run_id)
        )
        return {event.type: event.payload for event in events}


async def set_size(engine, size: int) -> None:
    async with session_scope(engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind="probe.tuned", field="size", value=size
        )


async def test_a_step_that_fails_one_time_runs_again_with_the_same_key(engine, receiver, post):
    receiver.failures = 1

    run = await run_to_end(engine, "bulletin.deliver", post.subject)

    assert run.state == RunState.FINISHED
    assert receiver.requests == [(f"{run.id}:deliver", "# Notes")] * 2
    assert post.is_delivered()


async def test_a_step_that_fails_each_time_fails_the_run_and_a_retry_runs_it_again(
    engine, receiver, post
):
    receiver.failures = 2

    run = await run_to_end(engine, "bulletin.deliver", post.subject)

    assert run.state == RunState.FAILED
    assert run.failure.startswith("HTTPStatusError: Server error '500 Internal Server Error'")
    assert len(receiver.requests) == 2

    retried = await retry(engine, run)

    assert retried.state == RunState.FINISHED, retried.failure
    assert receiver.requests[2:] == [(f"{retried.id}:deliver", "# Notes")]


async def test_the_feed_has_the_announcement_and_the_result(engine, counter):
    run = await run_to_end(engine, "probe.recover", counter.subject, limit=1)

    events = await list_events(engine, run.id)
    assert events["probe.added"]["count"] == 1
    assert events["workflow.finished"]["result"] == {"reason": "No more.", "is_full": True}


async def test_a_subscriber_in_web_hears_the_signal_of_a_fatal_error(engine, counter):
    heard = []

    async def hear(sender, **facts) -> None:
        heard.append(facts)

    with signal("probe.stopped").connected_to(hear):
        run = await run_to_end(engine, "probe.raise", counter.subject)
        async with asyncio.timeout(10):
            while not heard:
                await asyncio.sleep(0.05)

    assert (run.failure, run.failure_code) == ("No more.", "stopped")
    assert heard == [{"reason": "enough"}]


async def test_a_body_that_takes_another_way_fails_the_run_and_a_retry_goes_on_from_there(
    engine, counter
):
    run = await run_to_end(engine, "probe.drift", counter.subject)

    assert run.state == RunState.FAILED
    assert "Its operation 1 was 'step add', and it is now 'step refuse'" in run.failure
    assert counter.read() == 2

    retried = await retry(engine, run)

    assert retried.state == RunState.FINISHED, retried.failure
    # The step before the change kept its result.
    assert counter.read() == 3


async def test_a_cancel_stops_the_step_that_runs(engine, counter):
    run_id = await start(engine, "probe.tidy", counter.subject)
    await wait_for_count(counter, 1)

    async with session_scope(engine) as session:
        await (await session.get(Run, run_id)).cancel()

    # The step waits for 30 seconds, and adds 10 when something stops it.
    await wait_for_count(counter, 11)


async def test_a_run_keeps_the_settings_that_it_started_with(engine, counter):
    await set_size(engine, 5)
    run_id = await start(engine, "probe.tuned", counter.subject)
    async with asyncio.timeout(15):
        while not counter.read():
            await asyncio.sleep(0.05)
    await set_size(engine, 7)

    await wait_for(engine, run_id, RunState.FINISHED)

    assert counter.read() == 10


async def test_a_run_of_a_file_reads_when_the_run_before_it_started(engine, place):
    async def read_log() -> list[str]:
        run = await run_to_end(engine, "diary.describe", place.subject, note="new")
        assert run.state == RunState.FINISHED, run.failure
        [(log,)] = place.execute("SELECT log FROM diary_place WHERE id = :id")
        return log.split(", ")

    _, first_start, first_since = await read_log()
    _, _, second_since = await read_log()

    assert first_start.endswith("+05:30")
    assert (first_since, second_since) == ("", first_start)


async def test_the_runs_of_a_file_on_one_row_wait_in_line(engine, place):
    first = await start(engine, "diary.describe", place.subject, note="one")
    second = await start(engine, "diary.describe", place.subject, note="two")

    for run_id in (first, second):
        await wait_for(engine, run_id, RunState.FINISHED)

    # The second run has a ``since`` only when it began after the end of the first one.
    [(log,)] = place.execute("SELECT log FROM diary_place WHERE id = :id")
    note, _, since = log.split(", ")
    assert note == "two"
    assert since


async def test_a_workflow_file_belongs_to_no_app_and_takes_its_input(engine):
    run = await run_to_end(engine, "greet-new-person", person="Ada")

    assert (run.state, run.app) == (RunState.FINISHED, None)
    assert (await DBOS.get_workflow_status_async(run.id)).output == {"greeting": "Hello Ada"}


async def test_a_wrong_input_does_not_run(engine, counter):
    run = await run_to_end(engine, "probe.recover", counter.subject, limit="many")

    assert run.state == RunState.FAILED
    assert "valid integer" in run.failure
    assert counter.read() == 0
    with pytest.raises(WorkflowError, match="takes no input"):
        await start(engine, "probe.raise", counter.subject, limit=1)


async def park(engine, run_id: str, gate: str) -> Run:
    """The run ``run_id`` when it waits on ``gate``."""
    async with asyncio.timeout(30):
        while (run := await wait_for(engine, run_id, RunState.PARKED)).input_gate != gate:
            await asyncio.sleep(0.05)
    return run


async def get_output(run: Run) -> object:
    assert run.state == RunState.FINISHED, run.failure
    return (await DBOS.get_workflow_status_async(run.id)).output


async def list_runs(engine, kind: str) -> list[Run]:
    async with get_session(engine) as session:
        return list(await session.scalars(select(Run).where(Run.kind == kind)))


async def test_a_body_asks_waits_starts_and_reports_through_a_restart_of_web(engine, counter):
    run_id = await start(engine, "probe.converse", counter.subject)
    asked = await park(engine, run_id, "review")
    assert asked.input_request["context"] == "Look at this."
    assert asked.input_request["reply_fields"] == ["action", "answers", "note"]
    await asked.resume(action="approve", answered_by="op@example.com")
    asked = await park(engine, run_id, "password")
    # The gate ran its on_wait in the box, one time.
    assert counter.read() == 100

    await restart()
    await asked.resume(word="sesame")
    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)

    output = await get_output(run)
    # The replay after the restart starts nothing again.
    [greeted] = await list_runs(engine, "probe.greet")
    assert output == {
        "action": "approve",
        "word": "sesame",
        "is_answered": False,
        "run_id": greeted.id,
        "cost": 0.0,
        "has_duration": True,
    }
    greeted = await wait_for(engine, greeted.id, RunState.FINISHED)
    assert await get_output(greeted) == "Hello Bob"
    assert counter.read() == 101
    events = await list_events(engine, run_id)
    assert events["workflow.running"]["result"] == {"answered_by": "", "word": "sesame"}
    async with get_session(engine) as session:
        status = await Notification.get_status(session, run_id)
    assert "Almost done." in status.body


async def test_a_body_catches_a_gate_that_nobody_answered(engine, counter):
    run = await run_to_end(engine, "probe.ask", counter.subject, seconds=0.2, is_patient=True)

    assert await get_output(run) == "nobody"


async def test_only_the_account_of_a_run_on_a_row_with_an_owner_sees_it_and_its_activity(
    engine, counter
):
    diary = await run_to_end(engine, "probe.read_diary", {"type": "diary", "id": "1"})
    shared = await run_to_end(engine, "probe.recover", counter.subject, limit=1)
    assert (diary.state, shared.state) == (RunState.FINISHED, RunState.FINISHED)

    seen = []
    async with session_scope(engine) as session:
        other = await Account.get_or_create(session, "other@example.com")
        for account_id in (diary.account_id, other.id):
            account = await session.get(Account, account_id)
            history = Event.get_history(apps=[get_app("probe")], account=account)
            with_activity = {event.payload["run"] for event in await session.scalars(history)}
            for run_id in (diary.id, shared.id):
                run = await session.get(Run, run_id)
                seen.append((not await run.is_hidden_from(account), run_id in with_activity))

    assert seen == [(True, True), (True, True), (False, False), (True, True)]


async def test_a_retry_asks_again_after_a_gate_that_nobody_answered(engine, counter):
    run = await run_to_end(engine, "probe.ask", counter.subject, seconds=2)
    assert (run.state, run.failure_code) == (RunState.FAILED, "gate_timeout")

    async with get_session(engine) as session:
        retried_id = await (await session.get(Run, run.id)).retry()
    await (await park(engine, retried_id, "password")).resume(word="sesame")

    retried = await wait_for(engine, retried_id, RunState.FINISHED, RunState.FAILED)
    assert await get_output(retried) == "sesame"
    # The step on_wait of the first run told the person. It does not run again.
    assert counter.read() == 100


async def test_a_reply_that_does_not_fit_fails_the_run(engine, counter):
    run_id = await start(engine, "probe.ask", counter.subject)
    await (await park(engine, run_id, "password")).resume(number=1)

    run = await wait_for(engine, run_id, RunState.FAILED)

    assert "word\n  Field required" in run.failure


async def tell(engine, counter, what: str) -> object:
    run = await run_to_end(engine, "probe.tell", id=int(counter.subject["id"]), what=what)
    return await get_output(run)


@pytest.mark.parametrize(("what", "output"), [("checks", "green"), ("failure", "red")])
async def test_a_body_waits_for_what_another_run_answers(engine, counter, what, output):
    run_id = await start(engine, "probe.listen", counter.subject)
    async with asyncio.timeout(15):
        while (await wait_for(engine, run_id, RunState.RUNNING)).phase != "Waiting for checks":
            await asyncio.sleep(0.05)

    await tell(engine, counter, what)

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert await get_output(run) == output


async def test_a_body_answers_replaces_and_cancels_another_run(engine, counter):
    first_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, first_id, "password")

    second_id = await tell(engine, counter, "replace")
    assert (await wait_for(engine, first_id, RunState.CANCELLED)).id != second_id
    await park(engine, second_id, "password")
    await tell(engine, counter, "password")
    second = await wait_for(engine, second_id, RunState.FINISHED, RunState.FAILED)
    assert await get_output(second) == "sesame"

    third_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, third_id, "password")
    await tell(engine, counter, "cancel")
    assert (await wait_for(engine, third_id, RunState.CANCELLED)).failure == "enough"


async def test_a_body_starts_a_workflow_that_runs_in_web(engine, counter, monkeypatch):
    async def improve(self, instructions: str) -> str:
        return f"{instructions} Always."

    monkeypatch.setattr(ImproveInstructions, "run", improve)

    run_id = await tell(engine, counter, "improve")

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert await get_output(run) == "Be kind. Always."


async def test_a_retry_does_a_failed_operation_of_core_again(engine, counter, monkeypatch):
    items = app_registry.get("probe").workflows._items
    with monkeypatch.context() as past:
        past.delitem(items, "probe.ask")
        run = await run_to_end(engine, "probe.tell", id=int(counter.subject["id"]), what="replace")
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "Druks has no workflow probe.ask. Install the app or the file that declares it.",
    )

    retried = await retry(engine, run)

    started_id = await get_output(retried)
    await (await park(engine, started_id, "password")).resume(word="sesame")
    await wait_for(engine, started_id, RunState.FINISHED)


async def wait_for_count(counter, count: int) -> None:
    async with asyncio.timeout(15):
        while counter.read() < count:
            await asyncio.sleep(0.05)


@pytest.fixture
def other_box(tmp_path, apps_engine, monkeypatch):
    """Starts a box for the workflow ``probe.tuned``, always on one port."""
    write_probe(tmp_path / "site")
    port = get_free_port()
    client = BoxClient(f"http://127.0.0.1:{port}", release="r1", secret=SECRET)
    monkeypatch.setattr(get_workflow("probe.tuned"), "box", client)
    database_url = apps_engine.url.render_as_string(hide_password=False)
    return lambda: serve(tmp_path, database_url, port)


async def test_a_run_goes_on_when_the_box_comes_back(engine, counter, other_box, caplog):
    await set_size(engine, 1)
    with other_box() as box:
        box.put_files(FILES)
        run_id = await start(engine, "probe.tuned", counter.subject)
        # The first step finished, and the second one runs.
        await wait_for_count(counter, 2)
        box.process.kill()
        box.process.wait()
    with other_box() as box:
        async with asyncio.timeout(30):
            while "The box has no files yet" not in caplog.text:
                await asyncio.sleep(0.05)
        box.put_files(FILES)
        await wait_for(engine, run_id, RunState.FINISHED)

    # Only the step that did not finish ran again.
    assert counter.read() == 3


async def test_a_box_that_does_not_come_back_fails_the_run_and_a_retry_goes_on(
    engine,
    counter,
    other_box,
    monkeypatch,
):
    monkeypatch.setattr(box_client, "GIVE_UP_SECONDS", 1)
    await set_size(engine, 1)
    with other_box() as box:
        box.put_files(FILES)
        run_id = await start(engine, "probe.tuned", counter.subject)
        await wait_for_count(counter, 2)
        box.process.kill()
        run = await wait_for(engine, run_id, RunState.FAILED)

    assert run.failure.startswith("The apps box does not answer: ")

    with other_box() as box:
        box.put_files(FILES)
        # The retry keeps the settings of the run.
        await set_size(engine, 7)
        retried = await retry(engine, run)

    assert retried.state == RunState.FINISHED, retried.failure
    # Only the step that did not finish ran again.
    assert counter.read() == 3


async def test_a_run_goes_on_after_a_restart_of_web(engine, counter):
    await set_size(engine, 1)
    run_id = await start(engine, "probe.tuned", counter.subject)
    await wait_for_count(counter, 1)

    shutdown()
    init_dbos()
    await launch()

    await wait_for(engine, run_id, RunState.FINISHED)
    assert counter.read() >= 2


async def test_a_box_of_another_release_runs_only_the_runs_of_files(engine, counter, monkeypatch):
    old_box = BoxClient(f"http://127.0.0.1:{get_free_port()}", release="r0", secret=SECRET)
    workflow = get_workflow("probe.raise")
    file_workflow = get_workflow("greet-new-person")
    with monkeypatch.context() as past:
        past.setattr(workflow, "_release", "r0")
        for each in (workflow, file_workflow):
            past.setattr(each, "box", old_box)
        run_id = await start(engine, "probe.raise", counter.subject)
        file_run_id = await start(engine, "greet-new-person", person="Ada")
        for each in (run_id, file_run_id):
            await wait_for(engine, each, RunState.RUNNING)
    # Not before: a fast recovery would call the old box.
    await restart()

    run = await wait_for(engine, run_id, RunState.FAILED, RunState.FINISHED)
    file_run = await wait_for(engine, file_run_id, RunState.FAILED, RunState.FINISHED)

    assert "release r0, and the box serves the release r1" in run.failure
    assert file_run.state == RunState.FINISHED, file_run.failure
    async with get_session(engine) as session:
        assert not await (await session.get(Run, file_run_id)).get_release()


@pytest.fixture
def hosts(monkeypatch):
    """The fake sandboxes of the agents. ``checkouts`` holds each repository that a sandbox
    was prepared for."""
    with fake_hosts(monkeypatch) as hosts:

        async def prepare(self) -> None:
            hosts.checkouts.append((self.repo, self.ref))

        monkeypatch.setattr(RepoWorkspace, "get_secrets", AsyncMock(return_value=[]))
        monkeypatch.setattr(RepoWorkspace, "prepare", prepare)
        yield hosts


@pytest.fixture
def override(monkeypatch):
    """What a repository gives in place of a template."""
    override = AsyncMock(return_value=None)
    monkeypatch.setattr("druks.apps_box.instructions.resolve_override", override)
    return override


def list_prompts(hosts) -> list[str]:
    return [call.kwargs["prompt"] for call in hosts.run_agent.await_args_list]


async def list_calls(engine, run_id: str) -> list[AgentCall]:
    async with get_session(engine) as session:
        return await AgentCall.list_for_run(session, run_id)


async def answer_the_ask(engine, run: Run, control: str, answers: dict) -> None:
    """Answer as another person: the run is about a row that everyone sees."""
    async with session_scope(engine) as session:
        person = await Account.get_or_create(session, "other@example.com")
        run = await session.get(Run, run.id)
        reply = await validate_in_app_answer(
            session, run, account_id=person.id, control=control, answers=answers, edits={}, note=""
        )
        await run.resume(**reply)


@pytest.mark.parametrize("control", ["continue", "stop"])
async def test_bulletin_writes_a_post_and_a_person_decides(
    engine, hosts, post, apps_engine, control
):
    hosts.run_agent = answering({"text": "# Draft"}, agent="bulletin.draft")
    run_id = await start(engine, "bulletin.write", post.subject)
    async with asyncio.timeout(30):
        run = await wait_for(engine, run_id, RunState.PARKED, RunState.FAILED)
    assert run.state == RunState.PARKED, run.failure

    await answer_the_ask(engine, run, control, {})

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    [prompt] = list_prompts(hosts)
    assert prompt.startswith("Write the post http://127.0.0.1")
    with apps_engine.connect() as connection:
        written = connection.scalar(
            text("SELECT text FROM bulletin_post WHERE id = :id"), {"id": post.subject["id"]}
        )
    assert written == "# Draft"
    [call] = await list_calls(engine, run_id)
    assert (call.agent, call.status) == ("bulletin.draft", AgentCallStatus.SUCCEEDED)


async def test_a_file_of_one_agent_reaches_the_prompt_of_the_next(engine, counter, hosts, override):
    hosts.outputs["/work/tides.png"] = b"tides"
    hosts.run_agent = answering({"charts": ["/work/tides.png"]}, {"text": "It rises."})

    run = await run_to_end(engine, "probe.describe", counter.subject)

    output = await get_output(run)
    assert output == {"id": output["id"], "name": "tides.png", "size": 5, "text": "IT RISES."}
    [(_, path, content)] = hosts.uploads
    assert content == b"tides"
    assert list_prompts(hosts) == [
        "Draw tides",
        f"Describe {path} and {path} in {get_repo_root('root')} for probe.describe, 0.",
    ]
    assert set(hosts.checkouts) == {("acme/widget", "next")}
    override.assert_awaited_once_with("probe/describe.md", repo="acme/widget")
    async with get_session(engine) as session:
        file = await session.get(FileRecord, output["id"])
        calls = await AgentCall.list_for_run(session, run.id)
        [artifact] = await session.scalars(
            select(Artifact).where(Artifact.agent_call_id.in_([call.id for call in calls]))
        )
    assert file.app == "probe"
    assert artifact.title == "Report"
    assert (await list_events(engine, run.id))["probe.reported"]["summary"] == "It rises."
    steps = await get_dbos_client().list_workflow_steps_async(run.id)
    names = [step["function_name"] for step in steps]
    assert "probe.describe.step.draw" in names
    assert "probe.describe.agent.probe.describe" in names


async def test_a_repository_overrides_a_prompt_of_the_box(engine, counter, hosts, override):
    override.return_value = "Look at {{ workspace.repo }}."
    hosts.outputs["/work/tides.png"] = b"tides"
    hosts.run_agent = answering({"charts": ["/work/tides.png"]}, {"text": "It rises."})

    run = await run_to_end(engine, "probe.describe", counter.subject)

    assert run.state == RunState.FINISHED, run.failure
    assert list_prompts(hosts)[1] == "Look at acme/widget."


async def test_an_answer_that_the_contract_refuses_gets_a_second_try_in_its_session(
    engine, counter, hosts, override
):
    hosts.outputs["/work/tides.png"] = b"tides"
    hosts.run_agent = answering(
        {"charts": ["/work/tides.png"]}, {"text": ""}, {"text": "It rises."}
    )

    run = await run_to_end(engine, "probe.describe", counter.subject)

    assert (await get_output(run))["text"] == "IT RISES."
    _, refused, repaired = hosts.run_agent.await_args_list
    assert "The report is empty" in repaired.kwargs["prompt"]
    session = refused.kwargs["artifact_dir"] / refused.kwargs["call_id"]
    assert repaired.args[0].continued_session == session / refused.args[0].session_filename


async def test_an_agent_that_fails_keeps_its_code_and_a_retry_calls_it_again(engine, post, hosts):
    hosts.run_agent = answering(HarnessTimeoutError("Too slow."), {"text": "# Draft"})

    run = await run_to_end(engine, "bulletin.write", post.subject)

    assert (run.state, run.failure, run.failure_code) == (RunState.FAILED, "Too slow.", "timeout")
    async with get_session(engine) as session:
        retried_id = await (await session.get(Run, run.id)).retry()
    await wait_for(engine, retried_id, RunState.PARKED)
    assert len(list_prompts(hosts)) == 2


async def test_a_prompt_that_fails_fails_the_run_with_its_reason(engine, counter, hosts):
    hosts.run_agent = answering()

    run = await run_to_end(engine, "probe.peek", counter.subject)

    assert run.state == RunState.FAILED
    assert "asks the sandbox for 'id'" in run.failure
    assert not hosts.run_agent.await_count


async def test_an_error_of_the_app_before_the_sandbox_keeps_its_code(engine, counter, hosts):
    run = await run_to_end(engine, "probe.no_brief", counter.subject)

    assert (run.state, run.failure, run.failure_code) == (
        RunState.FAILED,
        "No brief.",
        "stopped",
    )
    assert not hosts.log


async def test_a_restart_of_web_during_an_agent_call_does_the_earlier_calls_no_more(
    engine, counter, hosts, override
):
    hosts.outputs["/work/tides.png"] = b"tides"
    answer = answering({"charts": ["/work/tides.png"]}, {"text": "It rises."})
    is_working = asyncio.Event()

    async def run_agent(*args, **kwargs):
        if kwargs["agent"] == "probe.describe" and not is_working.is_set():
            is_working.set()
            await asyncio.Event().wait()
        return await answer(*args, **kwargs)

    hosts.run_agent = AsyncMock(side_effect=run_agent)
    run_id = await start(engine, "probe.describe", counter.subject)
    async with asyncio.timeout(30):
        await is_working.wait()

    await restart()

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert (await get_output(run))["text"] == "IT RISES."
    agents = [call.kwargs["agent"] for call in hosts.run_agent.await_args_list]
    assert agents == ["probe.draw", "probe.describe", "probe.describe"]


async def test_a_workflow_file_calls_its_own_instruction(engine, hosts):
    hosts.run_agent = answering({"praise": "Well done, Ada."})

    run = await run_to_end(engine, "praise-a-person", person="Ada")

    assert await get_output(run) == {"praise": "Well done, Ada."}
    assert list_prompts(hosts) == ["Praise Ada."]


async def test_core_reads_a_secret_that_the_box_names(engine, counter, hosts, monkeypatch):
    run = await run_to_end(engine, "probe.deploy", counter.subject)
    assert run.state == RunState.FAILED
    assert "cloudflare" in run.failure

    with monkeypatch.context() as past:
        past.delitem(service_registry._items, "cloudflare")
        run = await run_to_end(engine, "probe.deploy", counter.subject)
    assert "Druks has no secret cloudflare.api_token" in run.failure


async def test_web_declares_the_instructions_and_the_sandbox_of_the_box(engine):
    draw = get_instruction("probe.draw")
    assert (draw.name, draw.timeout, draw.app) == ("Draw", 900, "probe")
    async with get_session(engine) as session:
        config = await get_config(session, "probe.draw", None)
    assert config.timeout == 900
    assert "probe.github" in [each.label for each in Github.declarations()]
    look_up = get_instruction("look-up-a-person")
    assert (look_up.app, look_up.browser.is_multi_site) == (None, True)
    assert look_up.browser.read_only
    assert get_instruction("probe.deploy").secrets == (Cloudflare.fields.api_token,)
    workflow = get_workflow("probe.refuse")
    assert workflow.steps_reuse_sandbox
    script = workflow.sandbox.read_setup_script()
    assert script.count(b"druks_toolchain=$(mktemp -d)") == 1
    assert script.endswith(b"make tools\n")


def printing(answer: dict | str, *, code: int = 0, stderr: str = "") -> AsyncMock:
    """A script that prints ``answer``."""
    stdout = answer if type(answer) is str else json.dumps(answer)
    return AsyncMock(
        return_value=subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)
    )


async def get_step_names(run: Run) -> list[str]:
    steps = await get_dbos_client().list_workflow_steps_async(run.id)
    return [step["function_name"] for step in steps]


async def test_a_script_reads_its_row_and_its_answer_goes_to_the_row(engine, hosts, errand):
    hosts.script = printing({"size": 7})

    run = await run_to_end(engine, "errands.measure", errand.subject)

    assert run.state == RunState.FINISHED, run.failure
    [script] = hosts.script.await_args_list
    assert script.args == (["bash", "-c", "measure"],)
    assert json.loads(script.kwargs["stdin"])["record"]["note"] == "mail-1"
    assert errand.execute("SELECT note, size FROM errands_errand WHERE id = :id") == [
        ("mail-1!", 7)
    ]
    assert (await list_events(engine, run.id))["fields.written"]["summary"] == "measure: note, size"


@pytest.mark.parametrize(
    ("script", "failure"),
    [
        (
            printing({}, code=3, stderr="no ruler"),
            "exited with the code 3. The end of its stderr:\nno ruler",
        ),
        (
            printing("seven", stderr="no ruler"),
            "printed an answer that does not fit its outputs: Invalid JSON: expected value at "
            "line 1 column 1. Print one JSON object with the outputs of the step, and write each "
            "other line to stderr. The end of its stderr:\nno ruler",
        ),
    ],
)
async def test_a_person_corrects_a_field_after_a_script_failed_and_a_retry_reads_it(
    engine, hosts, errand, script, failure
):
    hosts.script = script
    run = await run_to_end(engine, "errands.measure", errand.subject)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The step 'measure' of the workflow 'errands.measure' {failure}",
    )
    assert errand.execute("SELECT size FROM errands_errand WHERE id = :id") == [(None,)]

    errand.execute("UPDATE errands_errand SET note = 'corrected' WHERE id = :id")
    hosts.script = printing({"size": 7})
    async with get_session(engine) as session:
        reply = await runs.retry_run(session, run.id)
    retried = await wait_for(engine, reply.run, RunState.FINISHED, RunState.FAILED)

    assert reply.message == "**Measure** started again."
    assert retried.state == RunState.FINISHED, retried.failure
    [script] = hosts.script.await_args_list
    assert json.loads(script.kwargs["stdin"])["record"]["note"] == "corrected"
    assert errand.execute("SELECT note, size FROM errands_errand WHERE id = :id") == [
        ("corrected!", 7)
    ]


async def test_a_file_that_a_script_prints_is_stored_before_its_sandbox_goes(engine, hosts):
    hosts.outputs["/work/tides.png"] = b"tides"
    hosts.script = printing({"chart": "/work/tides.png"})

    run = await run_to_end(engine, "errands.chart")

    assert run.state == RunState.FINISHED, run.failure
    chart = (await get_output(run))["chart"]
    assert chart == {
        "id": chart["id"],
        "name": "tides.png",
        "size": 5,
        "content_type": "image/png",
    }
    assert hosts.log[:3] == [("start", "host-1"), ("download", "host-1"), ("release", "host-1")]
    _, tell = hosts.script.await_args_list
    assert json.loads(tell.kwargs["stdin"])["workflow"]["chart"] == chart
    async with get_session(engine) as session:
        assert (await session.get(FileRecord, chart["id"])).app == "errands"


async def test_a_step_with_repeat_waits_between_its_tries(engine, hosts):
    answers = [printing({"is_done": is_done}).return_value for is_done in (False, True)]
    hosts.script = AsyncMock(side_effect=answers)

    run = await run_to_end(engine, "errands.poll")

    assert await get_output(run) == {"is_done": True}
    assert "DBOS.sleep" in await get_step_names(run)


async def test_a_start_that_core_refuses_is_a_feed_line_and_the_run_goes_on(
    engine, hosts, monkeypatch
):
    hosts.script = printing({"is_done": True})

    async def can_use_workflow(self, workflow):
        return workflow.kind != "errands.follow"

    with monkeypatch.context() as past:
        past.setattr(Account, "can_use_workflow", can_use_workflow)
        run = await run_to_end(engine, "errands.poll")
    assert run.state == RunState.FINISHED, run.failure
    refused = await list_runs(engine, "errands.follow")

    # With the access, the same workflow starts.
    await run_to_end(engine, "errands.poll")
    assert len(await list_runs(engine, "errands.follow")) == len(refused) + 1
    assert (await list_events(engine, run.id))["workflow.not_started"]["summary"].startswith(
        "follow: "
    )


async def test_a_restart_of_web_during_a_script_runs_only_that_script_again(engine, hosts):
    is_working = asyncio.Event()
    commands = []

    async def script(command, **kwargs):
        commands.append(command[-1])
        if command[-1] == "tell" and not is_working.is_set():
            is_working.set()
            await asyncio.Event().wait()
        return printing({"chart": None}).return_value

    hosts.script = script
    run_id = await start(engine, "errands.chart")
    async with asyncio.timeout(30):
        await is_working.wait()

    await restart()

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    assert commands == ["draw", "tell", "tell"]


def get_gmail_scopes(*access: str) -> list[str]:
    client = service_registry.get("gmail").Authentication.get_client()
    return list(client.get_scopes(access))


@pytest.fixture
async def ana(engine, monkeypatch):
    """A person with a sign-in to Gmail that lets no app run on it, and what Gmail answers."""
    gmail_client = import_module("druks.services.gmail.client").GmailClient
    get_message = create_autospec(gmail_client.get_message, return_value={"subject": "Hello"})
    monkeypatch.setattr(gmail_client, "get_message", get_message)
    monkeypatch.setattr("druks.services.base.Connection.get_access_token", AsyncMock())
    scopes = get_gmail_scopes("gmail.read", "gmail.modify")
    async with session_scope(engine) as session:
        account = await Account.get_or_create(session, "ana@example.com")
        sign_in = await VaultSecret.connect(
            session,
            Audience.service("gmail"),
            account_id=account.id,
            refresh_token="refresh",
            scopes=scopes,
            identity={"email": "ana@example.com"},
        )

    async def allow(*apps: str) -> None:
        token = current_account_id.set(account.id)
        try:
            async with get_session(engine) as session:
                await set_connection_apps(session, sign_in.id, list(apps))
        finally:
            current_account_id.reset(token)

    yield SimpleNamespace(sign_in=sign_in.id, allow=allow, get_message=get_message)
    async with session_scope(engine) as session:
        await (await session.get(VaultSecret, sign_in.id)).revoke("user")


async def test_a_run_waits_for_a_person_to_allow_the_app_and_then_acts_as_them(
    engine, hosts, errand, ana
):
    hosts.script = printing({})
    run_id = await start(engine, "errands.read_mail", errand.subject, host="ana@example.com")
    asked = await park(engine, run_id, "ask")
    assert asked.input_request["approver"] == "ana@example.com"
    assert "none of your sign-ins to Gmail allows" in asked.input_request["context"][0]["text"]
    ana.get_message.assert_not_awaited()

    await ana.allow("errands")

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    assert await get_output(run) == {"subject": "Hello"}
    assert ana.get_message.await_args.kwargs == {"message_id": "mail-1"}
    async with get_session(engine) as session:
        refs = await session.execute(
            select(SecretRef.name, SecretRef.secret_id, SecretRef.resources)
            .join(SandboxIdentity)
            .where(SandboxIdentity.run_id == run_id)
        )
    assert refs.all() == [("gmail", ana.sign_in, get_gmail_scopes("gmail.modify"))]


async def test_a_restart_of_web_while_a_run_finds_the_sign_in_of_a_person_and_waits_for_them(
    engine, hosts, errand, ana, monkeypatch
):
    find_sign_ins, is_working = hang_once(steps.find_sign_ins)
    monkeypatch.setattr(steps, "find_sign_ins", find_sign_ins)
    hosts.script = printing({})
    run_id = await start(engine, "errands.read_mail", errand.subject, host="ana@example.com")
    async with asyncio.timeout(30):
        await is_working.wait()

    await restart()
    await park(engine, run_id, "ask")
    await restart()
    await ana.allow("errands")

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    assert await get_output(run) == {"subject": "Hello"}


async def test_a_call_that_finds_nothing_fails_the_run_and_a_retry_reads_the_row_again(
    engine, hosts, errand, ana
):
    await ana.allow("errands")
    hosts.script = printing({})
    ana.get_message.return_value = None
    run = await run_to_end(engine, "errands.read_mail", errand.subject, host="ana@example.com")
    assert run.state == RunState.FAILED
    assert "Gmail has nothing for it" in run.failure

    errand.execute("UPDATE errands_errand SET note = 'mail-2' WHERE id = :id")
    ana.get_message.return_value = {"subject": "Hello"}
    retried = await retry(engine, run)

    assert await get_output(retried) == {"subject": "Hello"}
    assert ana.get_message.await_args.kwargs == {"message_id": "mail-2"}


async def test_core_refuses_a_sign_in_that_its_person_takes_back(
    engine, hosts, errand, ana, monkeypatch
):
    await ana.allow("errands")
    hosts.run_agent = answering({"advice": "Rest."})
    find_sign_ins = steps.find_sign_ins

    async def find_and_take_back(run, operation):
        found = await find_sign_ins(run, operation)
        await ana.allow()
        return found

    monkeypatch.setattr(steps, "find_sign_ins", find_and_take_back)

    for kind, step_name in (("errands.read_mail", "read"), ("errands.advise", "advise")):
        await ana.allow("errands")
        run = await run_to_end(engine, kind, errand.subject, host="ana@example.com")

        assert (run.state, run.failure) == (
            RunState.FAILED,
            f"The step '{step_name}' of the workflow '{kind}' did not run. The sign-in to gmail "
            "of ana@example.com allows the app 'errands' no more. Allow the app on it in "
            "Settings, then start the workflow again.",
        )
    ana.get_message.assert_not_awaited()
    assert not hosts.log


async def test_an_agent_acts_with_the_sign_in_of_a_person(engine, hosts, errand, ana):
    await ana.allow("errands")
    hosts.run_agent = answering({"advice": "Rest."})

    run = await run_to_end(engine, "errands.advise", errand.subject, host="ana@example.com")

    assert await get_output(run) == {"advice": "Rest."}
    async with get_session(engine) as session:
        sign_ins = await session.scalars(
            select(SecretRef.secret_id)
            .join(SandboxIdentity)
            .where(SandboxIdentity.run_id == run.id, SecretRef.name == "gmail")
        )
    assert sign_ins.all() == [ana.sign_in]


@pytest.fixture
async def postiz(engine):
    async with session_scope(engine):
        await connect_service(
            "postiz",
            identity={"api_url": "https://postiz.example.com/api"},
            secrets={"api_key": "key"},
        )
    yield
    async with session_scope(engine) as session:
        await service_registry.get("postiz").disconnect(session)


async def test_a_call_takes_a_file_of_an_earlier_step(engine, hosts, postiz, monkeypatch):
    taken = []

    async def upload_file(self, file: File) -> dict:
        taken.append((file.name, b"".join([chunk async for chunk in file.stream()])))
        return {"media_id": "m1", "media_path": "/m1"}

    postiz_client = import_module("druks.services.postiz.client").PostizClient
    monkeypatch.setattr(postiz_client, "upload_file", upload_file)
    hosts.outputs["/work/tides.png"] = b"tides"
    hosts.script = printing({"chart": "/work/tides.png"})

    run = await run_to_end(engine, "errands.publish_chart")

    assert run.state == RunState.FINISHED, run.failure
    assert await get_output(run) == {"media_id": "m1"}
    assert taken == [("tides.png", b"tides")]


async def test_a_call_with_once_that_lost_its_answer_fails_the_run_and_a_retry_calls_again(
    engine, postiz, monkeypatch
):
    is_called = asyncio.Event()
    postiz_client = import_module("druks.services.postiz.client").PostizClient

    async def create_post(self, post: dict) -> dict:
        is_called.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(postiz_client, "create_post", create_post)
    run_id = await start(engine, "publish-a-text-once", text="Hello")
    async with asyncio.timeout(30):
        await is_called.wait()

    await restart()

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FAILED
    assert "Druks got no answer of Postiz that it could read" in run.failure

    posts = []

    async def create_second_post(self, post: dict) -> dict:
        posts.append(post)
        return {"posts": []}

    monkeypatch.setattr(postiz_client, "create_post", create_second_post)
    retried = await retry(engine, run)
    assert retried.state == RunState.FINISHED, retried.failure
    assert posts == [{"text": "Hello"}]


@pytest.fixture
async def surveyor(engine):
    async with get_session(engine) as session:
        agent = Agent(
            name="Surveyor",
            slug="surveyor",
            description="Surveys code.",
            instructions="Be exact.",
            skills=[],
            services=[],
            harness="claude",
            model="anthropic/claude-opus-4-7",
            owner_id=await session.scalar(select(Account.id).where(Account.is_default)),
            is_private=False,
        )
        session.add(agent)
        await session.commit()
    yield agent
    async with session_scope(engine) as session:
        await session.delete(await session.get(Agent, agent.id))


async def test_each_sandbox_of_a_run_has_the_repository_at_one_commit_and_its_saved_agent(
    engine, hosts, surveyor, monkeypatch
):
    reads = []

    async def get_public_head_commit(repo):
        reads.append(repo)
        return PINNED

    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", get_public_head_commit
    )
    hosts.script = printing({})
    hosts.run_agent = answering({"summary": "Small."})

    run = await run_to_end(engine, "survey-a-repo", repo="acme/site")

    assert await get_output(run) == {"summary": "Small."}
    assert reads == ["acme/site"]
    pins = [(host, command[-1]) for host, command in hosts.checkouts if "reset" in command]
    assert pins == [("host-1", PINNED), ("host-2", PINNED)]
    [prompt] = list_prompts(hosts)
    assert prompt.endswith(f"Survey acme/site in {get_repo_root('root')}.")
    [call] = await list_calls(engine, run.id)
    assert call.model == "anthropic/claude-opus-4-7"


@pytest.mark.parametrize("stops_at", ["pin", "script", "agent"])
async def test_a_restart_of_web_keeps_the_repository_and_the_saved_agent_of_a_run(
    engine, hosts, surveyor, monkeypatch, stops_at
):
    answers = {
        "pin": AsyncMock(return_value=PINNED),
        "script": printing({}),
        "agent": answering({"summary": "Small."}),
    }
    answers[stops_at], is_working = hang_once(answers[stops_at])
    monkeypatch.setattr("druks.services.github.client.get_public_head_commit", answers["pin"])
    hosts.script = answers["script"]
    hosts.run_agent = answers["agent"]
    run_id = await start(engine, "survey-a-repo", repo="acme/site")
    async with asyncio.timeout(30):
        await is_working.wait()

    await restart()

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    assert await get_output(run) == {"summary": "Small."}
    assert {command[-1] for _, command in hosts.checkouts if "reset" in command} == {PINNED}
    assert (await list_calls(engine, run_id))[-1].model == "anthropic/claude-opus-4-7"


async def test_a_run_whose_saved_agent_is_missing_fails_before_a_sandbox(engine, hosts):
    run = await run_to_end(engine, "survey-a-repo", repo="acme/site")

    assert (run.state, "no agent has that slug" in run.failure) == (RunState.FAILED, True)
    assert not hosts.log


async def test_a_retry_starts_a_workflow_file_again_that_failed(engine, hosts):
    hosts.script = printing({}, code=1)
    run = await run_to_end(engine, "ask-for-a-test", person="op@example.com")
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'take' of the workflow 'ask-for-a-test' did not finish, because the workflow "
        "'test-a-person' failed: The step 'test' of the workflow 'test-a-person' exited with "
        "the code 1.",
    )

    hosts.script = printing({"grade": "A"})
    retried = await retry(engine, run)

    assert await get_output(retried) == {"grade": "A"}


async def test_a_restart_of_web_during_a_workflow_file_starts_it_only_once(engine, hosts):
    before = len(await list_runs(engine, "test-a-person"))
    hosts.script, is_working = hang_once(printing({"grade": "A"}))
    run_id = await start(engine, "ask-for-a-test", person="op@example.com")
    async with asyncio.timeout(30):
        await is_working.wait()

    await restart()

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    assert await get_output(run) == {"grade": "A"}
    assert len(await list_runs(engine, "test-a-person")) == before + 1


async def test_core_refuses_a_start_with_a_user_that_druks_does_not_have(engine, hosts):
    before = len(await list_runs(engine, "test-a-person"))

    run = await run_to_end(engine, "ask-for-a-test", person="nobody")

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'take' of the workflow 'ask-for-a-test' did not start the workflow "
        "'test-a-person': 'person' gives the username 'nobody', and no user of Druks has it. "
        "Give the username of a user who can use the app.",
    )
    assert len(await list_runs(engine, "test-a-person")) == before
