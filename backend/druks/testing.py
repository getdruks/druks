import asyncio
import base64
import os
import secrets
import tempfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
import psycopg.sql
import pytest
import redis.asyncio as aioredis
from blinker.base import default_namespace
from dbos import EnqueueOptions, run_dbos_database_migrations
from fastapi import FastAPI
from sqlalchemy import NullPool, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from uuid_utils import uuid7

# Under pytest, druks IS the test instance. Settings and app discovery run before
# collection, so the file and key come first. The empty file keeps the working
# directory's druks.toml out, and the key avoids an operator's environment.
# Importing druks.api.server sets up logging. The level keeps a session at WARNING,
# as make_settings does.
with tempfile.NamedTemporaryFile(suffix=".toml", delete=False) as _settings_file:
    _settings_path = Path(_settings_file.name)
os.environ.setdefault("DRUKS_CONFIG", str(_settings_path))
os.environ.setdefault("DRUKS_SECRETS_KEY", base64.b64encode(secrets.token_bytes(32)).decode())
os.environ.setdefault("DRUKS_LOG_LEVEL", "WARNING")
# One process runs a test, so it loads the apps and answers every route itself.
os.environ.setdefault("DRUKS_ROLE", "worker")

import druks.agents.models  # noqa: F401
import druks.browser.models  # noqa: F401
import druks.durable.models  # noqa: F401
import druks.files.models  # noqa: F401
import druks.harnesses.models  # noqa: F401
import druks.lessons.models  # noqa: F401
import druks.manifests.models  # noqa: F401
import druks.mcp.models  # noqa: F401
import druks.notifications.models  # noqa: F401
import druks.redis
import druks.schedules.models  # noqa: F401
import druks.services.models  # noqa: F401
import druks.skills.models  # noqa: F401
import druks.teams.models  # noqa: F401
import druks.user_settings.models  # noqa: F401
from druks import registry
from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.apps.loader import import_app_models, load_installed_apps
from druks.catalog import Catalog
from druks.catalog.enums import MadeWith
from druks.catalog.exceptions import CatalogMissingError
from druks.catalog.files import FileSet
from druks.catalog.models import CatalogRecord, Release, ReleaseCode
from druks.catalog.reader import get_stamp
from druks.database import configure_session, create_engine_from_url
from druks.db import db_session
from druks.durable import AgentCall, Run, engine
from druks.durable.datastructures import Subject
from druks.durable.dbos_state import DBOS_SYSTEM_SCHEMA, workflow_status
from druks.durable.deliveries import deliver
from druks.durable.engine import (
    _dbos_database_url,
    configure_engine,
    enqueue_in_transaction,
    list_tasks,
    step_session,
)
from druks.exceptions import SessionNotBoundError
from druks.manifests.definitions import _releases as kept_definitions
from druks.models import Base, StoredSubject
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.settings import Settings, configure_settings, get_settings
from druks.workflows import Workflow, WorkflowError, _bind_instance, current_workflow

# druks.testing is the author door for testing an app: these five, plus the
# fixtures the pytest11 entry point registers. Everything else here is the
# repository suite's own harness.
__all__ = [
    "asgi_client",
    "init_db",
    "run_workflow",
    "seed_call",
    "seed_run",
]

# The fixtures never read the application's settings: DRUKS_DATABASE_URL and
# DRUKS_REDIS_URL name a live instance, and these fixtures create tables and run
# FLUSHDB. They carry their own keys, defaulting to a database and a Redis index
# nothing else uses.
#
# Under pytest-xdist every worker is its own process, so it gets its own database and
# its own Redis index: a worker's FLUSHDB and rolled-back transactions must not reach
# the tests another worker is running. xdist names the worker in the environment
# ("gw0", "gw1", ...); a single-process run and the controller have none.
_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")


def worker_name(name: str) -> str:
    """Name a resource a test creates, such as a database, so no two workers share one."""
    return f"{name}_{_WORKER}" if _WORKER else name


def _worker_database_url(url: str) -> URL:
    parsed = make_url(url)
    return parsed.set(database=worker_name(parsed.database))


def _worker_redis_url(url: str) -> str:
    if not _WORKER:
        return url
    parsed = urlsplit(url)
    number = int(_WORKER.removeprefix("gw"))
    index = int(parsed.path.lstrip("/") or 0) - number
    # Index 0 is where the application's own Redis points by default, and a test flushes its index.
    if index < 0 or (index == 0 and number):
        raise RuntimeError(f"{_WORKER} has no Redis index left under {url}: use fewer workers")
    return urlunsplit(parsed._replace(path=f"/{index}"))


TEST_DATABASE_URL = _worker_database_url(
    os.environ.get(
        "DRUKS_TEST_DATABASE_URL", "postgresql+psycopg://druks:druks@localhost:5432/druks_test"
    )
).render_as_string(hide_password=False)
TEST_REDIS_URL = _worker_redis_url(
    os.environ.get("DRUKS_TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
)

# The rollback fixture's async connection, for consumers that need the bind
# itself (the app under test binds its ambient session factory to it).
_fixture_connection = None

# Discovery runs once for the session, and a broken app is an ordinary state to
# be in mid-edit. Holding the failure here lets a suite that never asks for a druks
# fixture finish, and gives one that does an error naming the app.
_discovery_error: Exception | None = None

# A request enters as in production: the task holds no session and none opens
# on demand, so a read the app never bound fails here as it fails there.
_in_request: ContextVar[bool] = ContextVar("_in_request", default=False)
# The signals that the request published, each as its id in the queue, if it has a row there,
# and what it delivers.
_request_signals: ContextVar[list[tuple[str | None, tuple]]] = ContextVar("_request_signals")


def _test_session() -> AsyncSession:
    # pytest-asyncio runs fixtures and the test body on different tasks, so a
    # harness task with no session gets its own on the fixture connection.
    if _in_request.get():
        raise SessionNotBoundError
    return db_session.session_factory()


async def _deliver_signal(
    session: AsyncSession, options: EnqueueOptions, *published: object
) -> str:
    """The queue of the signals in a test that launches no DBOS. No worker takes them, so a
    signal that a request published reaches its subscribers when the request ends, and any
    other one reaches them here."""
    if engine._initialized:
        return await enqueue_in_transaction(session, options, *published)
    queued_id = None
    # A test with a database of its own can have no tables of DBOS in it.
    if _fixture_connection and session.bind is _fixture_connection:
        queued_id = await enqueue_in_transaction(session, options, *published)
    if _in_request.get():
        _request_signals.get().append((queued_id, published))
    else:
        await _run_subscribers(queued_id, published)
    return options["workflow_id"]


async def _run_subscribers(queued_id: str | None, published: tuple) -> None:
    """Deliver the signal as the worker does, one time. An exception of a subscriber comes
    out, so that the test shows it."""
    if queued_id:
        # A request that rolled back left no row, and the second request of a webhook
        # delivery found the row of the first.
        async with step_session() as session:
            waiting = await session.execute(
                update(workflow_status)
                .where(
                    workflow_status.c.workflow_uuid == queued_id,
                    workflow_status.c.status == "ENQUEUED",
                )
                .values(status="SUCCESS")
            )
        if not waiting.rowcount:
            return
    await deliver(*published)


class _ProductionRequest:
    """Hide the harness session for the request. The test client runs on the
    caller's task, whose fixture session production never has."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        previous = db_session() if db_session.registry.has() else None
        db_session.registry.clear()
        token = _in_request.set(True)
        published = []
        signals_token = _request_signals.set(published)
        try:
            await self.app(scope, receive, send)
            for signal in published:
                await _run_subscribers(*signal)
        finally:
            _request_signals.reset(signals_token)
            _in_request.reset(token)
            if previous:
                db_session.registry.set(previous)


def pytest_load_initial_conftests(early_config, parser, args) -> None:
    """Finish the test mode the module began at import, before collection imports
    anything: the parts that need the pytest config or the test database."""
    global _discovery_error

    early_config.add_cleanup(_settings_path.unlink)
    if _WORKER:
        _create_worker_database()
    # Build the process settings only after its infrastructure points at the
    # database and Redis that the fixtures own.
    os.environ["DRUKS_DATABASE_URL"] = TEST_DATABASE_URL
    os.environ["DRUKS_REDIS_URL"] = TEST_REDIS_URL
    # Each xdist worker can launch its own DBOS, and together the default pools pass the
    # 100 connections that Postgres allows by default.
    os.environ["DRUKS_DBOS_POOL_SIZE"] = "5"
    settings = Settings()  # pyright: ignore[reportCallIssue]
    configure_settings(settings)
    # App commits become savepoints inside the fixture's outer transaction, which
    # remains available for rollback at test teardown.
    db_session.session_factory.configure(join_transaction_mode="create_savepoint")
    # A test database holds no installed manifest file.
    FileSet.given = FileSet()
    # A Workflow class resolves its declaring app at definition time, so
    # ownership must be claimed before collection imports a module that defines one.
    try:
        load_installed_apps()
    except Exception as error:  # noqa: BLE001 — re-raised from the fixtures below
        _discovery_error = error


@pytest.fixture(autouse=True)
def _restore_settings():
    settings = get_settings()
    yield
    configure_settings(settings)


@pytest.fixture(autouse=True)
def _signals_reach_subscribers() -> Iterator[None]:
    with mock.patch("druks.durable.deliveries.enqueue_in_transaction", _deliver_signal):
        yield


def _create_worker_database() -> None:
    """Make this worker's database if an earlier run left none; the single-process
    database is the one the operator already created."""
    target = make_url(TEST_DATABASE_URL)
    admin_url = target.set(drivername="postgresql", database="postgres")
    with psycopg.connect(admin_url.render_as_string(hide_password=False), autocommit=True) as admin:
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target.database,))
        if not exists.fetchone():
            admin.execute(
                psycopg.sql.SQL("CREATE DATABASE {}").format(
                    psycopg.sql.Identifier(target.database)
                )
            )


@pytest.fixture(scope="session")
def _druks_engine() -> Iterator[Engine]:
    if _discovery_error:
        raise _discovery_error
    engine = create_engine_from_url(TEST_DATABASE_URL)
    yield engine
    engine.dispose()


def init_db(engine: Engine) -> None:
    """Create every installed app's tables.
    Idempotent; production owns its schema through Alembic instead."""
    import_app_models()
    # citext backs the case-insensitive email columns and must exist before create_all.
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS citext"))
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        # A migration adds this row to another database.
        connection.execute(
            insert(ReleaseCode).values(id=ReleaseCode.IMAGE).on_conflict_do_nothing()
        )
    _releases.pop(engine.url, None)


# The last release that the harness added to each database: what the process had loaded,
# the records of it, and the id of the release.
_releases: dict[URL, tuple[list, dict, str]] = {}
# Each release that the harness added.
_added: set[str] = set()
_read_current_catalog = Catalog.current.__func__


def _list_loaded(api: FastAPI) -> list:
    """What a declaration, a load or a patch of a test changes. Two lists of one content
    have the same records, unless a test changed an object that one of the classes holds."""
    holders = [
        *registry.iter_apps(),
        *registry.iter_workflows(),
        *registry.service_registry.declared(),
    ]
    held = [
        *(value for holder in holders for value in vars(holder).values()),
        *registry.iter_instructions(),
        *registry.iter_events().values(),
    ]
    receivers = sum(len(signal.receivers) for signal in default_namespace.values())
    return [
        (get_stamp(), registry.get_definitions().files.digest),
        id(api),
        receivers,
        list_tasks(),
        [*map(id, holders), *map(id, held)],
    ]


async def _read_loaded_catalog(cls: type[Catalog], session: AsyncSession) -> Catalog:
    """``Catalog.current``, after the harness described what the process has loaded now. A
    test declares an app, a workflow or a setting at any time, and a server only before its
    start, where it installs them. The harness adds a release that no pointer names, because
    a test can hold the row of the pointer. It commits the release in a session of its own, so
    the rollback of the test keeps it, and a later test finds it or adds another. A release that
    the process itself installed, or moved to, has a catalog and stays as it is."""
    # Druks loads its settings again when it assembles its API.
    settings = get_settings()
    from druks.api.server import app
    from druks.catalog import writer

    configure_settings(settings)
    # ast-grep-ignore: rule-3 -- A test can put one answer in the place of the API.
    if not isinstance(app, FastAPI):
        return await _read_current_catalog(cls, session)
    definitions = registry.get_definitions()
    if definitions.release_id and (registry.get_pinned() or definitions.release_id not in _added):
        with suppress(CatalogMissingError):
            return await _read_current_catalog(cls, session)
    url = session.get_bind().engine.url
    loaded = _list_loaded(app)
    was_loaded, installed, release_id = _releases.get(url, (None, None, None))
    # A description takes up to 0.1 s, in which nothing else runs. A run of a durable test
    # opens many sessions, so it goes by what is loaded alone. ``druks_db``, which has one
    # connection, looks again in each transaction.
    transaction = session.sync_session.get_transaction()
    is_known = loaded == was_loaded and (
        session.get_bind() is session.get_bind().engine
        or (transaction and transaction is session.info.get("described"))
    )
    if not is_known:
        rows = writer.dump(writer.describe(app))
        records = {(row["kind"], row["name"]): row["record"] for row in rows}
        if installed != records or was_loaded[0] != loaded[0]:
            engine = create_async_engine(url, poolclass=NullPool)
            async with AsyncSession(engine) as own_session:
                release = Release(files_digest=definitions.files.digest, made_with=MadeWith.BOOT)
                own_session.add(release)
                await own_session.flush()
                release_id = release.id
                await CatalogRecord.write(own_session, release_id, get_stamp(), rows)
                await own_session.commit()
            await engine.dispose()
            _added.add(release_id)
        # The pages of an App file, which the description lists, set an attribute of its class.
        _releases[url] = _list_loaded(app), records, release_id
    # A run of this release finds its files here. The release in the database holds none.
    definitions.release_id = release_id
    kept_definitions[release_id] = definitions
    catalog = await _read_current_catalog(cls, session)
    session.info["described"] = session.sync_session.get_transaction()
    return catalog


Catalog.current = classmethod(_read_loaded_catalog)


@pytest.fixture(scope="session")
def _druks_schema(_druks_engine: Engine) -> Iterator[None]:
    init_db(_druks_engine)
    # DBOS's internal metadata retains an unresolved schema placeholder outside
    # its migration path, so tests build the system tables through its migrations.
    run_dbos_database_migrations(
        _dbos_database_url(_druks_engine.url.render_as_string(hide_password=False)),
        schema=DBOS_SYSTEM_SCHEMA,
    )
    yield


@pytest.fixture
async def druks_db(_druks_schema: None) -> AsyncIterator[AsyncSession]:
    # Per-test async engine: connections bind to the running event loop, and
    # pytest gives each test its own — NullPool so nothing pools across tests.
    global _fixture_connection
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    connection = await engine.connect()
    transaction = await connection.begin()
    configure_session(connection)
    configure_engine(connection)
    _fixture_connection = connection
    session = AsyncSession(
        connection,
        join_transaction_mode="create_savepoint",
        autoflush=True,
        expire_on_commit=False,
    )
    db_session.registry.set(session)
    unbound = db_session.registry.createfunc
    db_session.registry.createfunc = _test_session
    try:
        yield session
    finally:
        _fixture_connection = None
        db_session.registry.createfunc = unbound
        await db_session.remove()
        configure_engine(None)
        if transaction.is_active:
            await transaction.rollback()
        await connection.close()
        await engine.dispose()


async def _operator_account(session: SessionDep):
    account = await Account.get_or_create(session, "op@example.com")
    current_account_id.set(account.id)
    return account


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    defaults = {
        "data_dir": tmp_path,
        "database_url": TEST_DATABASE_URL,
        # The process key: secrets that a test stored stay readable after a swap.
        "secrets_key": os.environ["DRUKS_SECRETS_KEY"],
        "redis_url": TEST_REDIS_URL,
        "log_level": "WARNING",
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def configure_app_for_test(
    *,
    settings: Settings,
    engine: object | None = None,
    authenticated: bool = True,
):
    from druks.accounts.dependencies import current_account, current_session_account
    from druks.api.server import app

    if not engine:
        engine = _fixture_connection
    configure_session(engine)
    configure_settings(settings)
    if not any(middleware.cls is _ProductionRequest for middleware in app.user_middleware):
        app.add_middleware(_ProductionRequest)
    app.state.engine = engine
    if authenticated:
        app.dependency_overrides[current_account] = _operator_account
        app.dependency_overrides[current_session_account] = _operator_account
    return app


@asynccontextmanager
async def asgi_client(app) -> AsyncIterator[httpx.AsyncClient]:
    """An HTTP client for ``app`` on the caller's own event loop — the test
    fixtures' loop-bound connection rules out a portal-thread TestClient. No
    lifespan: a fixture's teardown runs in another task, and the app lifespan's
    anyio scopes cannot cross one; a test that needs the lifespan enters
    ``app.router.lifespan_context(app)`` itself, inline."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


class LoopClients:
    """A Redis client for each event loop, bound in place of the one client of the
    process. DBOS runs queued work on a loop of its own while the loop of the tests is
    stopped, between two tests. A connection works only on the loop that opened it."""

    def __init__(self) -> None:
        self.clients: dict[asyncio.AbstractEventLoop, aioredis.Redis] = {}

    def __getattr__(self, name: str):
        loop = asyncio.get_running_loop()
        if loop not in self.clients:
            self.clients[loop] = aioredis.from_url(TEST_REDIS_URL)
        return getattr(self.clients[loop], name)


@pytest.fixture
async def druks_client(druks_db: AsyncSession, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    from druks.accounts.dependencies import current_account, current_session_account

    dependencies = (current_account, current_session_account)
    app = configure_app_for_test(settings=make_settings(tmp_path))
    # ASGITransport, not TestClient: requests must run on this test's own event
    # loop — the fixture connection is bound to it, and a portal thread's loop
    # could never touch it.
    druks.redis._client = LoopClients()
    try:
        async with asgi_client(app) as client:
            yield client
    finally:
        for dependency in dependencies:
            if app.dependency_overrides.get(dependency) is _operator_account:
                del app.dependency_overrides[dependency]


@pytest.fixture
async def druks_redis() -> AsyncIterator[None]:
    if _discovery_error:
        raise _discovery_error
    async with aioredis.from_url(TEST_REDIS_URL) as client:
        await client.flushdb()
    druks.redis._client = LoopClients()
    yield


@pytest.fixture
def druks_without_dispatch() -> Iterator[None]:
    """Workflow starts, sends of a status, and run-phase writes become no-ops, so a
    test that stands up no durable engine still exercises the paths that reach for
    one. A cancel writes the terminal status DBOS would, since a Run's state derives
    from it."""

    async def _noop(*args, **kwargs):
        return ""

    async def _phase_noop(*args, **kwargs):
        pass

    async def _cancel(workflow_id: str) -> None:
        await db_session().execute(
            update(workflow_status)
            .where(workflow_status.c.workflow_uuid == workflow_id)
            .values(status="CANCELLED")
        )

    async def _no_steps(*args, **kwargs):
        return []

    with (
        mock.patch.object(Workflow, "start", classmethod(_noop)),
        mock.patch("druks.workflows.set_run_phase", _phase_noop),
        mock.patch("druks.durable.engine.cancel_workflow", _cancel),
        mock.patch("druks.durable.engine.list_workflow_steps", _no_steps),
        mock.patch("druks.durable.engine.debounce_workflow", _noop),
    ):
        yield


@pytest.fixture
def druks_without_remote_config(monkeypatch) -> None:
    """Every ``.druks`` namespace lookup misses, so prompts resolve to their bundled
    templates and app config to its declared defaults — no repo credentials."""

    async def _missing(**_kwargs):
        return

    monkeypatch.setattr("druks.prompts.resolver.fetch_file", _missing)
    monkeypatch.setattr("druks.apps.config.fetch_file", _missing)


async def run_workflow(
    workflow_class,
    *,
    subject: "Subject | StoredSubject | None" = None,
    account_id: str | None = None,
    **input,
) -> object:
    """Run a workflow's body against ``subject`` and return its result, without a
    durable engine — no checkpoints, no lifecycle events, no retries. Only the
    single-operation ``run()`` shape: a ``run_multistep`` body checkpoints each
    ``@step`` through the engine, which isn't here."""
    workflow_class._validate_subject(subject)
    if workflow_class._body_method != "run":
        raise WorkflowError(
            f"{workflow_class.__name__} orchestrates steps, and every @step checkpoints "
            "through the durable engine — run_workflow has none. Test its steps directly, "
            "or exercise the whole workflow against a live engine."
        )
    identity = None
    if subject:
        identity = subject.identity
    account = (
        await Account.get_for_run(db_session(), account_id)
        if account_id
        else await Account.get_or_create(db_session(), "op@example.com")
    )
    instance, run_kwargs = _bind_instance(workflow_class, identity, input, account=account)
    body = getattr(workflow_class, workflow_class._body_method)
    token = current_workflow.set(instance)
    account_token = current_account_id.set(account.id)
    try:
        result = await body.__wrapped__(instance, **run_kwargs)
        # A run fails on a result that is not JSON, so a test of the workflow does too.
        workflow_class._dump_result(result)
        return result
    finally:
        current_account_id.reset(account_token)
        current_workflow.reset(token)


async def seed_run(
    session: AsyncSession,
    *,
    kind: str,
    subject: Subject | StoredSubject | None = None,
    state: str = "running",
    run_id: str | None = None,
    input_gate: str | None = None,
    input_request: dict | None = None,
    failure: str | None = None,
    account_id: str | None = None,
    input: dict | None = None,
    result: object = None,
) -> Run:
    if state == "parked" and not input_gate:
        raise ValueError("input_gate is required for a parked run")
    if not account_id:
        account_id = (await Account.get_or_create(session, "op@example.com")).id
    run = Run(
        id=run_id or str(uuid7()),
        kind=kind,
        input_gate=input_gate,
        input_request=input_request,
        # A park stamps its time with its gate.
        input_requested_at=Base.utc_now() if input_gate else None,
        failure=failure,
        account_id=account_id,
        input=input,
        result=result,
    )
    session.add(run)
    await session.flush()
    await session.refresh(run, ["account"])
    identity = None
    if subject:
        identity = {**subject.identity, "key": subject.key}
    await seed_dbos_status(session, run.id, state, subject=identity)
    await session.refresh(run, ["state", "updated_at", "subject_key", "retry_from"])
    return run


async def seed_dbos_status(
    session: AsyncSession,
    run_id: str,
    state: str,
    *,
    subject: dict | None = None,
) -> None:
    """Write the ``dbos.workflow_status`` row a Run's ``state`` derives from. There is
    no state column, so a run seeded without this one reads as though it never ran."""
    status = {
        "scheduled": "ENQUEUED",
        "running": "PENDING",
        "parked": "PENDING",
        "finished": "SUCCESS",
        "failed": "ERROR",
        "cancelled": "CANCELLED",
    }[state]
    attributes = None
    if subject:
        attributes = {
            "subject_app": subject["app"],
            "subject_type": subject["type"],
            "subject_id": str(subject["id"]),
            # start() always stamps a key; an identity dict without one is named
            # by its id, Subject.key's own rule.
            "subject_key": subject.get("key") or str(subject["id"]),
        }
    await session.execute(
        workflow_status.insert().values(
            workflow_uuid=run_id,
            status=status,
            updated_at=int(Base.utc_now().timestamp() * 1000),
            attributes=attributes,
        )
    )
    await session.flush()


async def seed_call(
    session: AsyncSession,
    run: Run,
    agent: str,
    *,
    status: str = "succeeded",
    model: str = "gpt-5.5",
    last_error: str | None = None,
    subscription_id: str | None = None,
    api_key_id: str | None = None,
) -> AgentCall:
    """An agent call on a run, stamped with the id of the agent that made it."""
    if not (subscription_id or api_key_id):
        key = await VaultSecret.paste(
            session,
            Audience.provider(model.partition("/")[0]),
            "test-key",
            pasted_by=await Account.get_for_run(session, run.account_id),
        )
        api_key_id = key.id
    call = AgentCall(
        run_id=run.id,
        agent=agent,
        model=model,
        status=status,
        last_error=last_error,
        finished_at=Base.utc_now() if status != "running" else None,
        sandbox_host_id=f"test-host-{run.id}",
        subscription_id=subscription_id,
        api_key_id=api_key_id,
    )
    session.add(call)
    await session.flush()
    # The read side serializes billing and run off the row; a flush loads
    # neither, and under async a lazy touch is an error.
    await session.refresh(call, ["subscription", "api_key", "run"])
    return call
