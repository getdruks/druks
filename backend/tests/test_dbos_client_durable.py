import base64
import os
import pickle
from types import SimpleNamespace

import psycopg
import pytest
from dbos import WorkflowSerializationFormat, run_dbos_database_migrations
from dbos._dbos import _get_or_create_dbos_registry
from dbos._registrations import get_func_info
from druks.database import session_scope
from druks.durable import engine
from druks.durable.constants import PLATFORM_QUEUE, RUN_QUEUE, TASK_QUEUE
from druks.durable.dbos_state import DBOS_SYSTEM_SCHEMA
from druks.durable.exceptions import WorkerOnlyError
from druks.exceptions import DruksError
from druks.settings import Settings, configure_settings, get_settings
from druks.testing import worker_name
from sqlalchemy import NullPool, text
from sqlalchemy.ext.asyncio import create_async_engine

# What web does through the seam: it launches no DBOS, and what it does is in the tables that
# the worker reads. These tests start no worker, so the rows stay as web left them.
# test_worker_process.py runs the two processes.
PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DATABASE = worker_name("druks_dbos_client_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DATABASE}"

pytestmark = pytest.mark.asyncio(loop_scope="module")


@engine.workflow(name="roles.greet")
async def greet(name: str, *, greeting: str = "Hello") -> str:
    return f"{greeting}, {name}"


@engine.step(name="roles.post")
async def post(name: str) -> None: ...


@pytest.fixture(scope="module", autouse=True)
async def web():
    original_settings = get_settings()
    with psycopg.connect(f"{PG_BASE}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {DATABASE}")
    run_dbos_database_migrations(engine._dbos_database_url(URL), schema=DBOS_SYSTEM_SCHEMA)
    database = create_async_engine(URL, poolclass=NullPool)
    engine.configure_engine(database)
    configure_settings(Settings(database_url=URL))  # pyright: ignore[reportCallIssue]
    # The client can come from an earlier module, on the database of that module.
    engine.get_dbos_client.cache_clear()
    yield SimpleNamespace(database=database)
    engine.get_dbos_client.cache_clear()
    configure_settings(original_settings)
    await database.dispose()


async def _read(web, statement: str, **values: object) -> list:
    async with session_scope(web.database) as session:
        return list((await session.execute(text(statement), values)).mappings())


async def _read_queued(web, workflow_id: str) -> SimpleNamespace:
    [row] = await _read(
        web,
        "SELECT status.*, input.inputs AS arguments FROM dbos.workflow_status AS status "
        "LEFT JOIN dbos.workflow_input AS input USING (workflow_uuid) "
        "WHERE workflow_uuid = :id",
        id=workflow_id,
    )
    arguments = pickle.loads(base64.b64decode(row["arguments"] or row["inputs"]))
    return SimpleNamespace(**{**row, "arguments": arguments})


async def _set_event(web, workflow_id: str, key: str, value: str, serialization: str) -> None:
    async with session_scope(web.database) as session:
        await session.execute(
            text(
                "INSERT INTO dbos.workflow_events (workflow_uuid, key, value, serialization) "
                "VALUES (:id, :key, :value, :serialization)"
            ),
            {"id": workflow_id, "key": key, "value": value, "serialization": serialization},
        )


async def test_a_start_in_web_waits_in_the_queue_of_the_platform(web):
    await engine.start_workflow(greet, "Ana", greeting="Hola")
    # A step that runs alone has the name of the workflow that DBOS makes around it.
    await engine.start_workflow(post, "Ben")

    rows = await _read(
        web,
        "SELECT workflow_uuid FROM dbos.workflow_status WHERE queue_name = :queue ORDER BY name",
        queue=PLATFORM_QUEUE,
    )
    step, workflow = [await _read_queued(web, row["workflow_uuid"]) for row in rows]
    assert (step.name, step.status, step.arguments["args"]) == (
        "<temp>.roles.post",
        "ENQUEUED",
        ("Ben",),
    )
    assert (workflow.name, workflow.status) == ("roles.greet", "ENQUEUED")
    assert workflow.arguments == {"args": ("Ana",), "kwargs": {"greeting": "Hola"}}


async def test_web_queues_one_workflow_for_each_deduplication_id(web):
    first = await engine.enqueue_workflow(
        RUN_QUEUE, greet, "Ana", workflow_id="greet-ana", deduplication_id="ana"
    )
    second = await engine.enqueue_workflow(RUN_QUEUE, greet, "Ana", deduplication_id="ana")
    attributed = await engine.enqueue_workflow(
        RUN_QUEUE, greet, "Ben", attributes={"account": "ben"}, partition_key="line"
    )

    assert first == second == "greet-ana"
    queued = await _read_queued(web, attributed)
    assert (queued.queue_name, queued.queue_partition_key) == (RUN_QUEUE, "line")
    assert queued.attributes == {"account": "ben"}


async def test_web_cancels_and_retries_what_the_worker_ran(web):
    first = await engine.enqueue_workflow(TASK_QUEUE, greet, "Ana")

    await engine.cancel_workflow(first)
    [cancelled] = await engine.list_workflows([first])
    retry = await engine.fork_workflow(first, 1, queue_name=TASK_QUEUE)

    assert (cancelled.status, cancelled.input) == ("CANCELLED", None)
    queued = await _read_queued(web, retry)
    assert (queued.status, queued.forked_from) == ("ENQUEUED", first)


async def test_web_refuses_each_read_of_what_dbos_pickled(web):
    run_id = await engine.enqueue_workflow(TASK_QUEUE, greet, "Ana")
    pickled = base64.b64encode(pickle.dumps("Ana")).decode()
    await _set_event(web, run_id, "pickled", pickled, "py_pickle")
    await _set_event(web, run_id, "portable", '"approve"', "portable_json")

    for read in (
        engine.get_result(run_id),
        engine.get_workflow_status(run_id),
        engine.list_workflows([run_id], load_input=True),
        engine.list_workflows([run_id], load_output=True),
        engine.list_workflow_steps(run_id, load_output=True),
        engine.get_event(run_id, "pickled"),
    ):
        with pytest.raises(WorkerOnlyError, match="Only the worker reads"):
            await read

    assert issubclass(WorkerOnlyError, DruksError)
    assert await engine.list_workflow_steps(run_id) == []
    assert await engine.get_event(run_id, "portable") == "approve"
    assert await engine.get_event(run_id, "missing") is None


async def test_web_sets_pauses_and_deletes_a_schedule(web):
    await engine.set_schedule(
        "roles.daily", workflow_name="roles.greet", cron="0 9 * * *", timezone="Europe/Madrid"
    )
    await engine.pause_schedule("roles.daily")
    paused = await engine.get_schedule("roles.daily")
    await engine.resume_schedule("roles.daily")
    [active] = await engine.list_schedules(["roles."])
    await engine.delete_schedule("roles.daily")

    assert (paused["status"], paused["schedule"], paused["cron_timezone"]) == (
        "PAUSED",
        "0 9 * * *",
        "Europe/Madrid",
    )
    assert (active["status"], active["workflow_name"]) == ("ACTIVE", "roles.greet")
    assert await engine.get_schedule("roles.daily") is None


async def test_web_applies_no_schedules(web):
    await engine.set_schedule(
        "roles.other", workflow_name="roles.greet", cron="0 9 * * *", timezone="UTC"
    )

    async with session_scope(web.database) as session:
        with pytest.raises(WorkerOnlyError, match="Only the worker applies the schedules"):
            await engine.apply_schedules(session)

    # web declares no such schedule, and it stays.
    assert await engine.get_schedule("roles.other")


async def test_no_workflow_has_a_limit_of_recovery_attempts():
    # DBOS counts each restart of the worker as an attempt at a run that goes on. It names the
    # workflow around a step that can start alone ``<temp>.``, and its own ones have no prefix
    # of an app.
    limits = {
        name: get_func_info(function).max_recovery_attempts
        for name, function in _get_or_create_dbos_registry().workflow_info_map.items()
    }
    assert {"chat.deliver", "<temp>.notifications.call_action"} <= limits.keys()
    assert {name for name, limit in limits.items() if limit is not None} == set()


async def test_a_run_says_what_it_waits_on_in_portable_json(monkeypatch):
    from druks import workflows

    sent = []

    async def set_event(key, value, *, serialization_type):
        sent.append((key, value, serialization_type))

    monkeypatch.setattr(engine, "set_event", set_event)

    await workflows._set_waiting_on("approve")

    assert sent == [("waiting_on", "approve", WorkflowSerializationFormat.PORTABLE)]
