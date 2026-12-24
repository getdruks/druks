"""Runs of the workflows of an apps box: DBOS runs them here, and a real box their steps."""

# A test takes a fixture of test_apps_box as a parameter of the same name.
# ruff: noqa: F811

import asyncio
import os
import sys

import psycopg
import pytest
from blinker import signal
from conftest import connect_provider, snapshot_apps
from dbos import DBOS
from druks.accounts.models import Account
from druks.apps_box import client as box_client
from druks.apps_box.apps import declare_apps
from druks.apps_box.client import BoxClient
from druks.database import configure_session, get_session, session_scope
from druks.durable import Run, RunState
from druks.durable.engine import (
    configure_engine,
    get_dbos_client,
    init_dbos,
    launch,
    shutdown,
)
from druks.durable.exceptions import WorkflowError
from druks.events.models import Event
from druks.harnesses.providers import AnthropicProvider
from druks.registry import app_registry, get_workflow, workflow_registry
from druks.settings import Settings, configure_settings, get_settings
from druks.testing import init_db, worker_name
from druks.user_settings.models import SettingsOverride
from druks.workflows import register_workflows
from sqlalchemy import NullPool, create_engine, select
from sqlalchemy.ext.asyncio import create_async_engine
from test_apps_box import (  # noqa: F401 — the fixtures of the box
    FILES,
    PROBE_MODELS,
    PROBE_WORKFLOWS,
    SECRET,
    apps_engine,
    box,
    counter,
    get_free_port,
    place,
    post,
    receiver,
    serve,
    write_app,
)

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_apps_box_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture(scope="module", autouse=True)
async def engine(box):
    """A launched engine on a database of its own, with the workflows of ``box``."""
    original_settings = get_settings()
    apps, workflows = dict(app_registry._items), dict(workflow_registry._items)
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
    configure_settings(Settings(database_url=URL))  # pyright: ignore[reportCallIssue]
    get_dbos_client.cache_clear()
    async with session_scope(engine) as session:
        session.add(Account(username="op@example.com", is_default=True, timezone="Asia/Kolkata"))
        await session.flush()
        await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "token"}})
    init_dbos()
    await launch()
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
        for registry, items in ((app_registry, apps), (workflow_registry, workflows)):
            registry._items.clear()
            registry._items.update(items)
        restore_apps()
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


async def wait_for_count(counter, count: int) -> None:
    async with asyncio.timeout(15):
        while counter.read() < count:
            await asyncio.sleep(0.05)


@pytest.fixture
def other_box(tmp_path, apps_engine, monkeypatch):
    """Starts a box for the workflow ``probe.tuned``, always on one port."""
    write_app(tmp_path / "site", "probe", models=PROBE_MODELS, workflows=PROBE_WORKFLOWS)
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
        shutdown()
    init_dbos()
    await launch()

    run = await wait_for(engine, run_id, RunState.FAILED, RunState.FINISHED)
    file_run = await wait_for(engine, file_run_id, RunState.FAILED, RunState.FINISHED)

    assert "release r0, and the box serves the release r1" in run.failure
    assert file_run.state == RunState.FINISHED, file_run.failure
    async with get_session(engine) as session:
        assert not await (await session.get(Run, file_run_id)).get_release()
