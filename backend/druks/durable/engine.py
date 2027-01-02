"""Every call that Druks makes to DBOS. The worker launches DBOS and runs the workflows, so
there a call goes to DBOS itself. ``web``, and each ``druks`` command, launches none, so
there a call goes to the DBOS client: a start enters a queue, and the worker takes it.

DBOS pickles what a workflow takes and gives, and a pickle needs the classes of the app.
Only the worker promises to hold them, so every other process refuses such a read with
``WorkerOnlyError``. It also refuses to apply the schedules, because that deletes each one
that the process does not declare. A module calls a function here as
``engine.start_workflow``, and a test replaces it in this one place."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from functools import cache
from typing import Any

from dbos import (
    DBOS,
    ClientScheduleInput,
    DBOSClient,
    DBOSConfig,
    DebouncerClient,
    EnqueueOptions,
    SetEnqueueOptions,
    SetWorkflowAttributes,
    SetWorkflowID,
    StepInfo,
    StepOptions,
    WorkflowSchedule,
    WorkflowStatus,
    run_dbos_database_migrations,
)
from dbos._dbos import _get_or_create_dbos_registry
from dbos._error import DBOSQueueDeduplicatedError
from dbos._registrations import get_dbos_func_name, get_func_info
from opentelemetry import context as trace_context
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils import uuid7

from druks.catalog import Catalog
from druks.database import create_async_engine_from_url, session_scope
from druks.db import AutocommitSession, db_session
from druks.durable.constants import (
    NOTIFICATIONS_QUEUE,
    PAUSE_QUEUE,
    PLATFORM_QUEUE,
    RUN_QUEUE,
    SCHEDULES_LOCK,
    SIGNALS_QUEUE,
    SUBJECT_RUN_QUEUE,
    TASK_QUEUE,
    TICK_WORKFLOW,
    WORKER_THREADS,
)
from druks.durable.dbos_state import DBOS_SYSTEM_SCHEMA, workflow_events, workflow_status
from druks.durable.exceptions import FatalError, ScheduleUnavailable, WorkerOnlyError
from druks.harnesses.exceptions import HarnessError
from druks.locks import lock
from druks.schedules.constants import RUN_SCHEDULE_WORKFLOW
from druks.settings import get_settings
from druks.tracing import is_tracing
from druks.user_settings.models import InstallationSettings

_APPLICATION_NAME = "druks"

# Each queue and its options.
_QUEUES = {
    RUN_QUEUE: {},
    SUBJECT_RUN_QUEUE: {"partition_concurrency": 1},
    TASK_QUEUE: {},
    PAUSE_QUEUE: {},
    NOTIFICATIONS_QUEUE: {},
    # A person waits for what web starts, and DBOS looks at a queue once a second.
    PLATFORM_QUEUE: {"polling_interval_sec": 0.1},
    # A chat message from Slack is a signal too.
    SIGNALS_QUEUE: {"partition_concurrency": 1, "polling_interval_sec": 0.1},
}

# The name and the cron of each scheduled task.
_task_schedules: list[tuple[str, str]] = []

# Whether this process runs the workflows. Only the worker calls init_dbos().
_initialized = False
_engine = None


class _Workflows(dict[str, Callable]):
    """The workflows of this worker by name. DBOS looks one up when it takes a run from a
    queue, and a run of a name that it does not find waits for the next start. Someone can
    save a manifest file at any time, and ``web`` can start a run of it at once, so the look-up
    itself makes the workflow of such a file. The name of one has no dot."""

    def get(self, name: str, default: Callable | None = None) -> Callable | None:
        if name not in self and "." not in name.removesuffix(".scheduled"):
            # The workflows module imports this one.
            from druks.workflows import get_file_entry, get_file_tick  # noqa: PLC0415

            kind = name.removesuffix(".scheduled")
            get_file_entry(kind) if name == kind else get_file_tick(kind)
        return super().get(name, default)


def _dbos_database_url(database_url: str) -> str:
    return database_url.replace("postgresql+psycopg://", "postgresql://", 1)


def migrate_dbos(database_url: str) -> None:
    """Bring the tables of DBOS to its version. The client never does it, and ``web`` can
    start before the worker, whose launch does."""
    run_dbos_database_migrations(_dbos_database_url(database_url), schema=DBOS_SYSTEM_SCHEMA)


def init_dbos() -> None:
    """Construct the process DBOS singleton, which makes this process the worker.
    Idempotent; call before app autodiscovery registers workflows, and before launch()."""
    global _initialized
    if _initialized:
        return
    settings = get_settings()
    # System URL is the app database: DBOS self-migrates its bookkeeping into
    # the dbos schema there, so derived Run.state is a same-DB read.
    url = _dbos_database_url(settings.database_url.get_secret_value())
    config: DBOSConfig = {
        "name": _APPLICATION_NAME,
        "system_database_url": url,
        "sys_db_pool_size": settings.dbos_pool_size,
        "dbos_system_schema": DBOS_SYSTEM_SCHEMA,
        "log_level": settings.log_level,
        # One constant application version. DBOS recovers only the runs whose version
        # matches the process, and its default hashes workflow source: any edit to a
        # workflow would strand every parked run, because one host cannot drain them.
        "enable_patching": True,
        "max_executor_threads": WORKER_THREADS,
    }
    if is_tracing():
        config["enable_otlp"] = True
        config["otel_attribute_format"] = "semconv"
    # DBOS logs every exception that leaves a workflow, with no opt-out;
    # _execute_run already records a classified failure on the run.
    logging.getLogger("dbos").addFilter(
        lambda record: (
            not (
                record.exc_info
                # ast-grep-ignore: rule-3
                and isinstance(record.exc_info[1], (FatalError, HarnessError))
            )
        )
    )
    registry = _get_or_create_dbos_registry()
    registry.workflow_info_map = _Workflows(registry.workflow_info_map)
    DBOS(config=config)
    _initialized = True


@cache
def get_dbos_client() -> DBOSClient:
    """The client of DBOS. It also writes to DBOS inside a caller's transaction."""
    settings = get_settings()
    return DBOSClient(
        system_database_url=_dbos_database_url(settings.database_url.get_secret_value()),
        system_database_pool_size=settings.dbos_pool_size,
        dbos_system_schema=DBOS_SYSTEM_SCHEMA,
        application_name=_APPLICATION_NAME,
        lazy=True,
    )


def _get_dbos() -> type[DBOS] | DBOSClient:
    # Both have each method that a function below calls on what this gives. In a workflow
    # body DBOS records the call under a name of its own, so the worker never takes the
    # client for one: a replay would meet another name.
    return DBOS if _initialized else get_dbos_client()


def _require_worker(action: str) -> None:
    if not _initialized:
        raise WorkerOnlyError(action)


def is_worker() -> bool:
    """Whether this process runs the workflows."""
    return _initialized


def workflow(name: str) -> Callable[[Callable], Callable]:
    """Register the function as the durable workflow ``name``. DBOS counts each restart of
    the worker as an attempt at the runs that go on, and by default it gives a run up
    after 100. Druks sets no limit."""
    return DBOS.workflow(name=name, max_recovery_attempts=None)


def step(**options: Any) -> Callable[[Callable], Callable]:
    """Make the function a step of the workflow that calls it. A step can also start alone:
    DBOS then runs it as a workflow that it makes around the step. That one has no limit of
    attempts either, and only its registration can say so."""

    def register(function: Callable) -> Callable:
        registered = DBOS.step(**options)(function)
        get_func_info(registered).max_recovery_attempts = None  # type: ignore[union-attr]
        return registered

    return register


def list_workflow_names() -> set[str]:
    """The durable name of each workflow and task that this process registered."""
    return set(_get_or_create_dbos_registry().workflow_info_map)


def get_workflow_id() -> str | None:
    """The workflow whose body or step calls this. None outside a workflow, as in a request."""
    return DBOS.workflow_id


def is_in_step() -> bool:
    return bool(DBOS.step_status)


def get_step_id() -> int | None:
    """The number that DBOS gives the step that calls this in its workflow."""
    return DBOS.step_id


# Only the code of a workflow calls these, and only the worker runs it.
run_step = DBOS.run_step_async
recv = DBOS.recv_async
sleep = DBOS.sleep_async
set_event = DBOS.set_event_async
retrieve_workflow = DBOS.retrieve_workflow_async


async def start_workflow(function: Callable, *args: object, **kwargs: object) -> None:
    """Start the workflow ``function``, or a step that runs alone as a workflow. Commit what
    it reads first."""
    if _initialized:
        await DBOS.start_workflow_async(function, *args, **kwargs)
        return
    options: EnqueueOptions = {
        # DBOS keeps the name on the function that it registered. For a step that is the
        # workflow that DBOS made around it.
        "workflow_name": get_dbos_func_name(function.__orig_func),  # type: ignore[attr-defined]
        "queue_name": PLATFORM_QUEUE,
        # The workflow goes on in the trace of its start, as a direct start does.
        "otel_context": trace_context.get_current(),
    }
    await get_dbos_client().enqueue_async(options, *args, **kwargs)


async def enqueue_workflow(
    queue_name: str,
    function: Callable,
    *args: object,
    workflow_id: str | None = None,
    attributes: dict | None = None,
    deduplication_id: str | None = None,
    partition_key: str | None = None,
) -> str:
    """Put the workflow ``function`` in a queue, and return its id. While another workflow
    holds ``deduplication_id``, nothing enters the queue, and this returns the id of that
    workflow."""
    policy = "return-existing" if deduplication_id else None
    if _initialized:
        with (
            SetWorkflowID(workflow_id) if workflow_id else nullcontext(),
            SetWorkflowAttributes(attributes),
            SetEnqueueOptions(
                deduplication_id=deduplication_id,
                duplication_policy=policy,
                queue_partition_key=partition_key,
            ),
        ):
            handle = await DBOS.enqueue_workflow_async(queue_name, function, *args)
        return handle.workflow_id
    options: EnqueueOptions = {
        "workflow_name": get_dbos_func_name(function.__orig_func),  # type: ignore[attr-defined]
        "queue_name": queue_name,
    }
    given = {
        "workflow_id": workflow_id,
        "attributes": attributes,
        "deduplication_id": deduplication_id,
        "duplication_policy": policy,
        "queue_partition_key": partition_key,
    }
    options |= {name: value for name, value in given.items() if value}
    handle = await get_dbos_client().enqueue_async(options, *args)
    return handle.workflow_id


async def debounce_workflow(
    options: EnqueueOptions,
    key: str,
    *args: object,
    delay_seconds: float,
    limit_seconds: float,
) -> None:
    """Enqueue the workflow that ``options`` names once ``key`` stays quiet for
    ``delay_seconds``, or ``limit_seconds`` after its first call. It runs with the arguments
    of the last call."""
    debouncer = DebouncerClient(get_dbos_client(), options, debounce_timeout_sec=limit_seconds)
    await debouncer.debounce_async(key, delay_seconds, *args)


async def send(
    workflow_id: str, message: object, *, topic: str, idempotency_key: str | None = None
) -> None:
    """Send the message that the workflow's ``recv`` on ``topic`` takes."""
    await _get_dbos().send_async(workflow_id, message, topic=topic, idempotency_key=idempotency_key)


async def send_in_transaction(
    session: AsyncSession, workflow_id: str, message: object, *, topic: str
) -> None:
    """Send the message when the session's transaction commits."""
    await session.run_sync(
        get_dbos_client().send_in_transaction,
        destination_id=workflow_id,
        message=message,
        topic=topic,
    )


async def cancel_workflow(workflow_id: str) -> None:
    await _get_dbos().cancel_workflow_async(workflow_id)


async def fork_workflow(
    workflow_id: str,
    start_step: int,
    *,
    queue_name: str,
    fork_id: str | None = None,
    queue_partition_key: str | None = None,
    replacement_children: dict[str, str] | None = None,
) -> str:
    """Enqueue a copy of the workflow as ``fork_id``, or under an id of its own, and give the
    id. The copy keeps the results of the steps before ``start_step``."""
    fork_id = fork_id or str(uuid7())
    with SetWorkflowID(fork_id):
        await _get_dbos().fork_workflow_async(
            workflow_id,
            start_step,
            queue_name=queue_name,
            queue_partition_key=queue_partition_key,
            replacement_children=replacement_children,
        )
    return fork_id


async def list_workflows(
    workflow_ids: Sequence[str], *, load_input: bool = False, load_output: bool = False
) -> list[WorkflowStatus]:
    """The workflows with these ids. ``load_output`` also loads the error of a workflow."""
    if load_input or load_output:
        _require_worker("reads the input, the result and the error of a workflow")
    return await _get_dbos().list_workflows_async(
        workflow_ids=list(workflow_ids), load_input=load_input, load_output=load_output
    )


async def list_workflow_steps(workflow_id: str, *, load_output: bool = False) -> list[StepInfo]:
    """The steps that the workflow recorded, in their order. Only with ``load_output`` a step
    holds its result and its error."""
    if load_output:
        _require_worker("reads the result and the error of a step")
    return await _get_dbos().list_workflow_steps_async(workflow_id, load_output=load_output)


async def get_workflow_status(workflow_id: str) -> WorkflowStatus | None:
    _require_worker("reads the input, the result and the error of a workflow")
    return await DBOS.get_workflow_status_async(workflow_id)


async def get_result(workflow_id: str) -> Any:
    """What the workflow gives, or its error raised here. This waits until it ends."""
    _require_worker("reads the result of a workflow")
    return await DBOS.get_result_async(workflow_id)


async def get_event(workflow_id: str, key: str) -> Any:
    """The value that the workflow last set for ``key``, or None. Only the worker reads one
    that the workflow did not set as portable JSON."""
    if _initialized:
        return await DBOS.get_event_async(workflow_id, key, timeout_seconds=0)
    async with bound_session() as session:
        event = (
            await session.execute(
                select(workflow_events.c.value, workflow_events.c.serialization).where(
                    workflow_events.c.workflow_uuid == workflow_id, workflow_events.c.key == key
                )
            )
        ).one_or_none()
    if event:
        if event.serialization != "portable_json":
            raise WorkerOnlyError(f"reads the event {key!r} of a workflow")
        return json.loads(event.value)
    return


async def list_schedules(names: Sequence[str] | None = None) -> list[WorkflowSchedule]:
    """Each schedule whose name starts with one of ``names``, or every schedule."""
    return await _get_dbos().list_schedules_async(
        schedule_name_prefix=list(names) if names else None
    )


async def get_schedule(name: str) -> WorkflowSchedule | None:
    return await _get_dbos().get_schedule_async(name)


async def set_schedule(
    name: str, *, workflow_name: str, cron: str, timezone: str, context: dict | None = None
) -> None:
    """Make the schedule, or replace it. Either way it fires from now on. The worker runs
    ``workflow_name`` at each of its times."""
    schedule: ClientScheduleInput = {
        "schedule_name": name,
        "workflow_name": workflow_name,
        "schedule": cron,
        "context": context,
        "cron_timezone": timezone,
    }
    # DBOS itself takes the function, and only its client takes the name.
    await get_dbos_client().apply_schedules_async([schedule])


async def delete_schedule(name: str) -> None:
    await _get_dbos().delete_schedule_async(name)


async def pause_schedule(name: str) -> None:
    await _get_dbos().pause_schedule_async(name)


async def resume_schedule(name: str) -> None:
    await _get_dbos().resume_schedule_async(name)


def register_task_schedule(name: str, cron: str) -> None:
    _task_schedules.append((name, cron))


def list_tasks() -> list[tuple[str, str]]:
    """The name and the cron of each task that runs on a schedule."""
    return list(_task_schedules)


async def apply_schedules(session: AsyncSession) -> None:
    """Bring the schedules of DBOS to what the release declares and to the settings. A
    schedule that it does not declare goes away. Two calls at once do what one does."""
    if not _initialized:
        raise WorkerOnlyError(
            "applies the schedules", instead="Enqueue druks.core.tasks.apply_schedules."
        )
    async with lock(SCHEDULES_LOCK):
        await _apply_schedules(session)


async def _apply_schedules(session: AsyncSession) -> None:
    # The schedules module imports this one, so this import cannot be at the top.
    from druks.schedules.models import Schedule  # noqa: PLC0415

    catalog = await Catalog.current(session)
    scheduled = [workflow for workflow in catalog.workflows.values() if workflow.every]
    declared = {workflow.kind for workflow in scheduled} | catalog.tasks.keys()
    rows = await list_schedules()
    # A person's schedules are rows, not declarations: this keeps them and only moves
    # each one to the timezone of its account.
    existing = {
        row["schedule_name"]: row for row in rows if row["workflow_name"] != RUN_SCHEDULE_WORKFLOW
    }
    for name in existing.keys() - declared:
        await delete_schedule(name)
    account_timezones = {
        schedule.schedule_name: schedule.account.local_timezone
        for schedule in await session.scalars(select(Schedule).where(Schedule.is_active))
    }
    # Evaluate in the installation timezone so daily cadence follows DST.
    # A person's timezone must not move a shared schedule.
    timezone = get_settings().timezone
    for row in rows:
        # A schedule that a request is still making has no committed row yet.
        account_timezone = account_timezones.get(row["schedule_name"])
        if account_timezone and row["cron_timezone"] != account_timezone:
            await set_schedule(
                row["schedule_name"],
                workflow_name=row["workflow_name"],
                cron=row["schedule"],
                timezone=account_timezone,
                context=row["context"],
            )
    for workflow in scheduled:
        cron = await workflow.get_schedule(session)
        current = existing.get(workflow.kind)
        if not cron:
            await delete_schedule(workflow.kind)
            continue
        is_enabled = await workflow.has_enabled_schedule(session)
        if current and not is_enabled:
            await pause_schedule(workflow.kind)
        name, context = f"{workflow.kind}.scheduled", None
        if workflow.is_manifest:
            name, context = TICK_WORKFLOW, {"kind": workflow.kind}
        wanted = {"workflow_name": name, "schedule": cron, "cron_timezone": timezone}
        if not current or any(current[key] != value for key, value in wanted.items()):
            await set_schedule(
                workflow.kind, workflow_name=name, cron=cron, timezone=timezone, context=context
            )
        if is_enabled:
            await resume_schedule(workflow.kind)
        elif not current:
            await pause_schedule(workflow.kind)
    # A task's every= is a fixed UTC cadence the code owns, not an operator's.
    for name, cron in _task_schedules:
        current = existing.get(name)
        if not current or current["schedule"] != cron or current["cron_timezone"] != "UTC":
            await set_schedule(name, workflow_name=name, cron=cron, timezone="UTC")


async def trigger_schedule(kind: str) -> str:
    """Queue one invocation now and return its run. A paused schedule stays paused."""
    if not await get_schedule(kind):
        raise ScheduleUnavailable(
            f"DBOS holds no schedule '{kind}'. Retry after the scheduler starts."
        )
    handle = await asyncio.to_thread(_get_dbos().trigger_schedule, kind)
    return handle.get_workflow_id()


async def launch() -> None:
    # Called with the serving loop running, so DBOS captures it as the main
    # loop and async steps share it. Queues persist in the system database and
    # must be registered after launch.
    DBOS.launch()
    # Subscribers hold a connection while they run, and can take a second one, for a token that
    # they refresh. Half of the pool, twice, leaves the overflow to the steps of the runs.
    limits = {SIGNALS_QUEUE: {"worker_concurrency": max(1, get_settings().database_pool_size // 2)}}
    for name, options in _QUEUES.items():
        await DBOS.register_queue_async(name, **options, **limits.get(name, {}))
    async with session_scope(_step_engine()) as session:
        # Commit the singleton before concurrent settings requests can create it.
        await InstallationSettings.get_or_create(session)
        await apply_schedules(session)


def shutdown() -> None:
    # No-op when this process never launched DBOS — a test that runs the app
    # lifespan with app.state.engine pre-set skips the branch that launches it
    # — so the lifespan can call shutdown() unconditionally.
    global _initialized
    if _initialized:
        DBOS.destroy()
        _initialized = False


def configure_engine(engine) -> None:
    global _engine
    _engine = engine


def _step_engine():
    global _engine
    if not _engine:
        _engine = create_async_engine_from_url(get_settings().database_url.get_secret_value())
    return _engine


def step_session() -> AbstractAsyncContextManager[AsyncSession]:
    # One transaction for the block: core's own short units of row work.
    return session_scope(_step_engine())


def autocommit_session() -> AbstractAsyncContextManager[AsyncSession]:
    # Author code in a step and on the box: each operation commits on its own, so
    # the code holds no connection between operations; atomic() groups writes.
    return session_scope(_step_engine(), AutocommitSession)


async def enqueue_in_transaction(
    session: AsyncSession, options: EnqueueOptions, *args: object
) -> str:
    """Enqueue a workflow in the session's transaction: it enters the queue when the
    transaction commits, and a rollback drops it. Returns the workflow that holds the
    deduplication slot: this one, or the live one."""
    while True:
        try:
            # The savepoint drops a held slot's collision; the caller's transaction goes on.
            async with session.begin_nested():
                await session.run_sync(
                    lambda sync: get_dbos_client().enqueue_in_transaction(sync, options, *args)
                )
            return options["workflow_id"]
        except DBOSQueueDeduplicatedError:
            holder = await session.scalar(
                select(workflow_status.c.workflow_uuid).where(
                    workflow_status.c.queue_name == options["queue_name"],
                    workflow_status.c.deduplication_id == options["deduplication_id"],
                )
            )
            if holder:
                return holder
            # The holder ended between the collision and the read, so the slot is free.


@asynccontextmanager
async def bound_session() -> AsyncIterator[AsyncSession]:
    # The session this task already holds, else a step's own for the block: a
    # body starts a child run outside any step and holds none.
    if db_session.registry.has():
        yield db_session()
        return
    async with step_session() as session:
        yield session


async def run_recorded(name: str, work: Callable[[AsyncSession], Awaitable]):
    """In a workflow body, ``work`` is one checkpoint named ``name`` with a transaction of
    its own, and a replay does not run it again. Elsewhere it runs in the session of the
    caller."""

    async def checkpoint():
        async with step_session() as session:
            return await work(session)

    if get_workflow_id() and not is_in_step():
        return await run_step(StepOptions(name=name), checkpoint)
    async with bound_session() as session:
        return await work(session)
