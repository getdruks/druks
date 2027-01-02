import base64
import json
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import jwt as pyjwt
import pytest
from blinker import default_namespace, signal
from cryptography.hazmat.primitives.asymmetric import rsa
from druks import tracing, workflows
from druks.accounts import jwt as assertion
from druks.accounts.context import current_start_confirmed
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.server import app
from druks.apps import App
from druks.catalog import writer
from druks.catalog.enums import MadeWith
from druks.catalog.files import FileSet, SourceFile
from druks.catalog.models import Release
from druks.catalog.reader import get_stamp
from druks.chat.service import publish
from druks.database import create_engine_from_url, session_scope
from druks.db import db_session
from druks.durable.dbos_state import DBOS_SYSTEM_SCHEMA, workflow_status
from druks.durable.engine import _QUEUES, _workflow_schedules
from druks.durable.enums import AgentCallStatus
from druks.harnesses.providers import AnthropicProvider
from druks.manifests import build, check, steps
from druks.manifests.candidate import Candidate
from druks.manifests.exceptions import ManifestError
from druks.manifests.files import ManifestFile
from druks.mcp.catalog import mcp_server_registry
from druks.models import Base
from druks.registry import (
    _app_classes,
    _app_packages,
    app_registry,
    event_registry,
    instruction_registry,
    service_registry,
    webhook_registry,
    workflow_registry,
)
from druks.sandbox.datastructures import AgentResult
from druks.schemas import InstructionOutput
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import Settings, Traces, configure_settings, get_settings
from druks.testing import (
    TEST_DATABASE_URL,
    configure_app_for_test,
    make_settings,
    seed_call,
    seed_run,
)
from druks.webhooks import WebhookEvent
from druks.workflows import Workflow, current_workflow
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp.server.auth.providers.jwt import JWTVerifier
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.propagate import get_global_textmap, set_global_textmap
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.test.globals_test import reset_trace_globals
from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.hybrid import hybrid_method

# DBOS looks at a queue once a second by default, and each run that a test starts waits for
# the next look.
for _options in _QUEUES.values():
    _options["polling_interval_sec"] = 0.05

# What a process propagates before tracing sets its own.
_TEXTMAP = get_global_textmap()


IDENTITY_HEADER = "X-ExeDev-Email"
MANAGER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
FORM_TEXT = (
    '[TextField(name="title", label="Title", is_required=True, placeholder="A short title"), '
    'TextAreaField(name="notes", label="Notes", help_text="Anything else to know."), '
    'NumberField(name="budget", label="Budget", minimum=0, maximum=100, step=5, value=10), '
    'SelectField(name="where", label="Where", options=[Option("Staging", value="staging"), '
    'Option("Production", value="production")], value="staging"), '
    'MultiSelectField(name="tags", label="Tags", options=[Option("Rack", value="rack"), '
    'Option("Shelf", value="shelf")], value=["rack"]), '
    'RadioField(name="size", label="Size", is_required=True, options=[Option("Small", '
    'value="s"), Option("Large", value="l")]), '
    'CheckboxField(name="notify", label="Notify the owner", value=True)]'
)
_MANAGER_JWKS = {
    "keys": [
        {
            **pyjwt.algorithms.RSAAlgorithm.to_jwk(MANAGER_KEY.public_key(), as_dict=True),
            "kid": "manager-1",
        }
    ]
}


class ConfigOutput(InstructionOutput):
    ok: bool


class InTestModule:
    """An app that a test declares next to its workflows. It is no package, so it has
    nothing to import and no files of its own."""

    @classmethod
    def discover(cls) -> list[ModuleType]:
        return []

    @classmethod
    def package_dir(cls) -> None:
        return


async def admin_account(session: SessionDep) -> Account:
    """An admin in the session of the request, as ``current_account`` gives one."""
    account = await Account.get_or_create(session, "admin@example.com")
    account.role = Role.ADMIN
    return account


class Probes(App):
    name = "probes"
    config_probe = workflows.Instruction(prompt="probe.md", contract=ConfigOutput)


CONFIG_PROBE = Probes.config_probe
# The head commit of each repository that a test reads with no token.
PINNED = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


def settings_client(tmp_path: Path) -> TestClient:
    return TestClient(configure_app_for_test(settings=make_settings(tmp_path)))


def header_app(tmp_path: Path, **settings: object) -> FastAPI:
    """The API with the edge's identity header, which enrolls each new person."""
    identity = {"mode": "header", "header": IDENTITY_HEADER}
    return configure_app_for_test(
        settings=make_settings(tmp_path, identity=identity, **settings), authenticated=False
    )


def header_client(tmp_path: Path) -> TestClient:
    return TestClient(header_app(tmp_path))


async def read_model_card(client: httpx.AsyncClient, username: str) -> dict:
    """The block that the model card of Set up Druks holds for ``username``: the ways to
    connect a model, or the connected model."""
    page = await client.get("/api/apps/chat/pages/model", headers={IDENTITY_HEADER: username})
    assert page.status_code == 200, page.text
    [card] = page.json()["blocks"]
    [block] = card["blocks"]
    return block


async def connect_anthropic_subscription(email: str) -> VaultSecret:
    return await connect_provider(
        AnthropicProvider, {"claudeAiOauth": {"accessToken": email}}, provider_email=email
    )


async def publish_turn_text(conversation_id: str, message_id: str, texts: list[str]) -> None:
    """Put each of ``texts`` in the conversation's live stream as a message chunk of the turn
    of ``message_id``, the way Druks copies the bridge events. The page's own entries come
    around them."""
    await publish(conversation_id, {"type": "messages"})
    for sequence, text in enumerate(texts, 1):
        update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
        await publish(
            conversation_id,
            {
                "type": "event",
                "sequence": sequence,
                "epoch": "sandbox-one",
                "messageId": message_id,
                "notification": {"sessionId": "session-one", "update": update},
            },
        )
    await publish(conversation_id, {"type": "cost", "messageId": message_id, "costUsd": 0.1})


async def connect_service(slug: str, *, identity: dict, secrets: dict) -> VaultSecret:
    """Seed the vault row that a finished connect flow leaves for a service."""
    return await VaultSecret.store(
        db_session(),
        service_registry.get(slug).secret_kind,
        Audience.service(slug),
        identity=identity,
        secrets=secrets,
    )


async def install_service(
    slug: str,
    *,
    access_token: str,
    identity: dict,
    secrets: dict | None = None,
    scopes: tuple[str, ...] = (),
) -> VaultSecret:
    """Seed the rows that a finished install leaves: the service's row and its own grant,
    with the scopes that the install granted."""
    row = await connect_service(slug, identity=identity, secrets=secrets or {})
    await VaultSecret.connect(
        db_session(),
        Audience.service(slug),
        account_id=None,
        refresh_token="",
        scopes=list(scopes),
        secrets={"access_token": access_token},
    )
    return row


async def installation_key() -> VaultSecret:
    account = await Account.get_or_create(db_session(), "op@example.com")
    return await VaultSecret.paste(
        db_session(), Audience.provider("anthropic"), "test-key", pasted_by=account
    )


def capture_spans(settings: Settings) -> Callable[[], tuple[ReadableSpan, ...]]:
    """Trace into memory, through the privacy boundary of a real installation, until
    reset_tracing(). The reader returns the spans that a real installation sends out of the
    process."""
    exporter = InMemorySpanExporter()
    # The exporter in memory takes the place of the collector that the endpoint names.
    traces = Traces(endpoint="https://collector.example.com/v1/traces")
    with patch.object(tracing, "OTLPSpanExporter", return_value=exporter):
        tracing.init_tracing(settings.model_copy(update={"traces": traces}))

    def read() -> tuple[ReadableSpan, ...]:
        # The batch holds a span until a flush hands it to the exporter.
        tracing._provider.force_flush()
        return exporter.get_finished_spans()

    return read


def reset_tracing() -> None:
    """Leave tracing as a new process finds it."""
    tracing._provider.shutdown()
    HTTPXClientInstrumentor().uninstrument()
    tracing._provider = None
    reset_trace_globals()
    set_global_textmap(_TEXTMAP)


@pytest.fixture
def declared_services():
    # A Service subclass registers itself when Python defines it. A test declares its
    # services inside this fixture and leaves the registry as found.
    saved = dict(service_registry._items)
    yield
    service_registry._items.clear()
    service_registry._items.update(saved)


@pytest.fixture
def tmp_data_dir(tmp_path):
    # What a test writes under the data directory lands in its own tmp_path.
    configure_settings(get_settings().model_copy(update={"data_dir": tmp_path}))


@pytest.fixture
def registered_apps():
    # A test that calls load_installed_apps() leaves the registries as found.
    saved = {
        registry: dict(registry._items)
        for registry in (
            app_registry,
            workflow_registry,
            instruction_registry,
        )
    }
    yield
    for registry, items in saved.items():
        registry._items.clear()
        registry._items.update(items)


@pytest.fixture(autouse=True)
async def _redis(druks_redis):
    yield


@pytest.fixture(autouse=True)
def _no_durable_dispatch(request, monkeypatch):
    # Routes start durable work, and agent runs push a DBOS phase event. A test that
    # runs no DBOS engine gets a no-op for each of those calls. The *_durable tests run
    # the real engine.
    if "durable" in request.module.__name__:
        return

    async def _noop(*args, **kwargs):
        return ""

    async def _phase_noop(*args, **kwargs):
        pass

    async def _dbos_cancel(workflow_id: str) -> None:
        # DBOS's half of Run.cancel(). Without a launched engine, the real call raises. The
        # derived state needs the terminal status that the real call writes.
        await db_session().execute(
            update(workflow_status)
            .where(workflow_status.c.workflow_uuid == workflow_id)
            .values(status="CANCELLED")
        )

    async def _no_steps(*args, **kwargs):
        return []

    # monkeypatch, not mock.patch: when a test patches one of these too, monkeypatch
    # undoes both in reverse order and puts the real attribute back.
    monkeypatch.setattr(Workflow, "start", classmethod(_noop))
    monkeypatch.setattr("druks.workflows.set_run_phase", _phase_noop)
    monkeypatch.setattr("druks.durable.engine.cancel_workflow", _dbos_cancel)
    monkeypatch.setattr("druks.durable.engine.list_workflow_steps", _no_steps)
    monkeypatch.setattr("druks.durable.engine.start_workflow", _noop)
    monkeypatch.setattr("druks.durable.engine.debounce_workflow", _noop)


@pytest.fixture(scope="session", autouse=True)
def _reset_test_database():
    # The repository suite owns its scratch database and starts from a clean
    # application and DBOS schema. The shipped fixtures never destroy schemas. This
    # runs before any test, so the shipped session fixture builds onto the fresh one.
    engine = create_engine_from_url(TEST_DATABASE_URL)
    with engine.connect() as connection:
        connection.exec_driver_sql("DROP SCHEMA IF EXISTS public CASCADE")
        connection.exec_driver_sql("CREATE SCHEMA public")
        connection.exec_driver_sql(f"DROP SCHEMA IF EXISTS {DBOS_SYSTEM_SCHEMA} CASCADE")
        connection.commit()
    engine.dispose()
    yield


@pytest.fixture
def registry_state():
    # Catalog loads and test registrations change the MCP registry of the process. The
    # fixture restores it, so the entries of a test do not leak into the rest of the
    # suite.
    saved = dict(mcp_server_registry._items)
    yield
    mcp_server_registry._items.clear()
    mcp_server_registry._items.update(saved)


def snapshot_apps() -> Callable[[], None]:
    # An App class files itself, with what it declares, when Python defines it. A test
    # that defines one calls the returned function, and the apps are then as found.
    classes, packages = dict(_app_classes), dict(_app_packages)

    def restore() -> None:
        _app_classes.clear()
        _app_classes.update(classes)
        _app_packages.clear()
        _app_packages.update(packages)

    return restore


def snapshot_webhooks() -> Callable[[], None]:
    # A webhook and its events file themselves when Python first imports their module. Python
    # keeps the module of a service, so the returned function drops only what a test declares.
    webhooks, events = dict(webhook_registry._items), dict(event_registry)

    def restore() -> None:
        for items, found in ((webhook_registry._items, webhooks), (event_registry, events)):
            of_services = {
                name: declared
                for name, declared in items.items()
                if declared.__module__.startswith("druks.services.")
            }
            items.clear()
            items.update(found | of_services)

    return restore


@pytest.fixture
def declared_apps():
    # A test that defines an App class inside this fixture leaves the apps as found.
    restore = snapshot_apps()
    yield
    restore()


def list_events_with_manifest_receiver() -> set[str]:
    return {
        name
        for name, event in default_namespace.items()
        if steps.start_on_event in event.receivers_for(name)
    }


def read_manifests(folder: Path) -> FileSet:
    """The manifest files of ``folder`` as a release holds them. A file that Druks refuses
    stands for one that an older Druks installed."""
    return FileSet(tuple(ManifestFile.list_sources(ManifestFile.read_folder(folder))))


async def install_manifests(folder: Path) -> str:
    """Make the files of ``folder`` the current release, as ``druks apps install --only``
    does, with no check and no catalog. A process runs them after ``load_installed_apps``."""
    async with session_scope() as session:
        parent = await FileSet.current(session)
        installed = parent.put(read_manifests(folder).files, is_whole=True)
        manifests = {
            Path(file.file_name): ManifestFile.of_source(file).manifest
            for file in installed.own_files
            if file.kind != "Agent"
        }
        # A file that Druks refuses stands for an installed one, so its release has the same
        # watchers of the services as before.
        if all(manifests.values()):
            installed = installed.replace_service_files(list_service_files(manifests))
        release = await Release.install(
            session,
            installed,
            parent=parent.release_id,
            made_with=MadeWith.CLI,
        )
    return release.id


async def read_installed() -> dict[str, str]:
    """The text of each installed file, by file name."""
    async with session_scope() as session:
        release = await FileSet.current(session)
    return {file.file_name: file.text for file in release.own_files}


def list_service_files(manifests: dict) -> list[SourceFile]:
    """The watchers of the services that ``manifests`` leave, as the load adds them."""
    return [
        SourceFile(
            kind="Watcher",
            name=watcher.name,
            file_name=path.name,
            text=path.read_text(),
            origin=f"service:{watcher.watches}",
        )
        for path, watcher in check.read_service_watchers(manifests).items()
    ]


# What a test of the process itself puts back.
build_in_own_process = Candidate._build


@pytest.fixture(autouse=True)
def checks_candidates_here(monkeypatch):
    """Check the files of a candidate in the process of the test. Druks does it in a process of
    its own, which takes five seconds and knows nothing that a test declares."""

    async def check_here(candidate: Candidate) -> build.Build:
        given = candidate.files
        try:
            right, stays = check.check_change(given.texts, candidate.before.texts)
        except ManifestError as error:
            return build.Build(problems=build.group_by_file(str(error).splitlines(), given))
        kept = build.group_by_file(stays, given)
        yaml_files = {path for path in given.texts if path.suffix == ".yaml"}
        own = {path: right[path] for path in yaml_files & right.keys()}
        if own.keys() != yaml_files:
            return build.Build(files=given.files, kept=kept)
        return build.Build(
            files=given.replace_service_files(list_service_files(own)).files,
            kept=kept,
            stamp=get_stamp(),
            rows=writer.dump(writer.describe(app)),
        )

    monkeypatch.setattr(Candidate, "_build", check_here)


@pytest.fixture
def manifests(tmp_path, tmp_data_dir, registered_apps, monkeypatch):
    """A folder of manifest files. ``load_installed_apps`` loads them as the files of the
    current release, and ``install_manifests`` makes them one in the database."""
    folder = tmp_path / "manifests"
    folder.mkdir()
    monkeypatch.setattr(FileSet, "read_start", lambda: read_manifests(folder))
    monkeypatch.setattr(FileSet, "loaded", FileSet.loaded)
    restore_apps = snapshot_apps()
    tables = set(Base.metadata.tables)
    events = set(event_registry)
    received = list_events_with_manifest_receiver()
    schedules = list(_workflow_schedules)
    yield folder
    restore_apps()
    # A later test that launches DBOS runs each schedule of the process.
    _workflow_schedules[:] = schedules
    # Druks runs the watcher of a service in each later test while its event has a receiver.
    for name in list_events_with_manifest_receiver() - received:
        signal(name).disconnect(steps.start_on_event)
    # Python keeps the module of a webhook, so only the event of a Watcher file goes.
    for name in set(event_registry) - events:
        if not issubclass(event_registry[name], WebhookEvent):
            del event_registry[name]
    for name in set(Base.metadata.tables) - tables:
        Base.metadata.remove(Base.metadata.tables[name])
    for name in [name for name in sys.modules if name.startswith("druks_manifest_")]:
        del sys.modules[name]


# These modules manage their own engine and database, and commit for real. Each DBOS
# durable test has its own database, with worker connections that read across the
# commit. The alembic migration test has its own AUTOCOMMIT engine and drops the DDL
# that it makes. The rollback model hides their writes, or does not see them, so they
# opt out and reset themselves. Every other module gets transaction rollback, the
# durable unit tests that use the fixtures here included.
_OWN_DATABASE_MODULES = {
    "test_durable_sdk",
    "test_lesson_review_durable",
    "test_notifications_durable",
    "test_provider_subscription_persistence",
    "test_sandbox_refresh_durable",
    "test_manifest_apps_durable",
    "test_app_migrations",
    "test_proof_app_migration",
    "test_worker_process",
    "test_dbos_client_durable",
    "test_release_upgrade",
}


def pytest_collection_modifyitems(items):
    # A sync fixture cannot call getfixturevalue on the async druks_db. Each test
    # outside the own-database modules gets it in its fixture list, so the test
    # runs inside the rollback transaction.
    for item in items:
        module = item.module.__name__.rsplit(".", 1)[-1]
        if module in _OWN_DATABASE_MODULES:
            continue
        if not hasattr(item, "fixturenames") or "druks_db" in item.fixturenames:
            continue
        item.fixturenames.append("druks_db")


@pytest.fixture(autouse=True)
def _reset_app_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _no_druks_namespace_fetches(monkeypatch):
    """Answer every fetch from a ``.druks`` namespace with no file, as a 404 does.
    Without the fixture, ``render_prompt`` with a ``repo`` and the read of an app's config
    call GitHub, which needs App credentials that tests do not have. Prompts then use the
    bundled templates, and configs use their model defaults. A test of the override or
    config path patches ``fetch_file`` itself."""

    async def _none(**_kwargs):
        return None

    monkeypatch.setattr("druks.prompts.resolver.fetch_file", _none)
    monkeypatch.setattr("druks.apps.config.fetch_file", _none)


@pytest.fixture(autouse=True)
def _built_agent_templates(monkeypatch):
    """Answer the template of every workflow's box with one built template. Every agent's
    box boots from a template, and tests have no Drukbox. A test of the template path
    patches ``get_template_id`` itself."""
    monkeypatch.setattr("druks.workflows.get_template_id", AsyncMock(return_value="template"))


@pytest.fixture(autouse=True)
def _no_github_repository_reads(monkeypatch):
    """Answer each read of a repository with no token as GitHub answers a public
    repository, under the name that the read gives. Tests connect no GitHub App, so each
    add, edit and start that gives a repository reads it with no token, and each run of
    a repository reads its head commit, ``PINNED``, the same way. A test of a read
    patches the read itself."""

    async def _public(repo):
        return {"full_name": repo}

    async def _head(repo):
        return PINNED

    monkeypatch.setattr("druks.services.github.client.get_public_repository", _public)
    monkeypatch.setattr("druks.services.github.client.get_public_head_commit", _head)


@pytest.fixture
def manager_keys(monkeypatch):
    assertion._verifier.cache_clear()

    async def fetch_jwks(self):
        return _MANAGER_JWKS

    monkeypatch.setattr(JWTVerifier, "_fetch_jwks", fetch_jwks)
    yield
    assertion._verifier.cache_clear()


@pytest.fixture
def microsoft(monkeypatch):
    """Entra and Graph: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def tiktok_api(monkeypatch):
    """The TikTok API for Business: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


def bind_ambient_session(session) -> None:
    db_session.registry.set(session)


@asynccontextmanager
async def record_queries(session: AsyncSession) -> AsyncIterator[list[str]]:
    """The text of each query that ``session`` sends in the block. The session is bound to
    one connection, as ``druks_db`` is."""
    queries = []

    def record_query(connection, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    connection = session.bind.sync_connection
    event.listen(connection, "before_cursor_execute", record_query)
    try:
        yield queries
    finally:
        event.remove(connection, "before_cursor_execute", record_query)


def hide_row(monkeypatch: pytest.MonkeyPatch, model: type[Base], row_id: int) -> None:
    """Hide the row ``row_id`` of ``model`` from each caller. A page asks the rule for one
    row, and for the rows of a query."""
    is_visible_to = hybrid_method(lambda row, account: row.id != row_id)
    monkeypatch.setattr(model, "is_visible_to", is_visible_to)


def set_endpoint(endpoint: str) -> None:
    """Give the installation the address ``endpoint``."""
    settings = get_settings()
    urls = settings.urls.model_copy(update={"endpoint": endpoint})
    configure_settings(settings.model_copy(update={"urls": urls}))


def make_jwt(claims: dict) -> str:
    """An unsigned JWT that carries ``claims``. The providers read claims with no signature
    check."""
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


async def connect_provider(
    provider,
    payload: dict,
    *,
    provider_email: str = "op@example.com",
    refresh_token_expires_at: datetime | None = None,
):
    """Seed the vault row that a finished OAuth connect flow leaves for a subscription."""
    account = await Account.get_or_create(db_session(), provider_email)
    _, expires_at = provider._refresh_state(payload)
    return await VaultSecret.store(
        db_session(),
        SecretKind.SUBSCRIPTION,
        Audience.provider(provider.id),
        account_id=account.id,
        secrets=payload,
        identity={"email": provider_email},
        expires_at=expires_at,
        refresh_token_expires_at=refresh_token_expires_at,
    )


def make_agent_result(output, *, agent="agent", error=None, cost_usd=None, cost_metadata=None):
    # An AgentResult that a faked run_agent returns, so the agent call records and parses it.
    # The status follows the error, as in the sandbox: a failed result always says why.
    return AgentResult(
        output=output,
        run_id="run-test",
        sandbox_host_id="host-test",
        model="anthropic/claude-opus-4-7",
        agent=agent,
        status=AgentCallStatus.FAILED if error else AgentCallStatus.SUCCEEDED,
        started_at=datetime.now(UTC),
        cost_usd=cost_usd,
        cost_metadata=cost_metadata,
        error=error,
    )


async def finish_agent_run(call, *, status=None, last_error=None):
    # Mark a seeded AgentCall finished. In production, AgentCall.record builds the finished row.
    call.status = (status or AgentCallStatus.SUCCEEDED).value
    call.last_error = last_error
    call.finished_at = Base.utc_now()
    await db_session().flush()
    return call


async def make_test_note(body: str = "a note"):
    """The platform suite's subject. It belongs to the proof app, not to software_factory,
    because the behavior of the platform must hold for the rows of any app."""
    return await Note.create(body=body)


async def seed_note_run(session, *, note=None, state: str = "running", **kwargs):
    """A run on a note. The function seeds a note when the caller gives none."""
    subject = note or await make_test_note()
    return await seed_run(session, kind=Summarize.kind, subject=subject, state=state, **kwargs)


@pytest.fixture
def direct_steps(monkeypatch):
    """Run each DBOS step in place, and return the options of each step that ran. A run that
    parks sends its account no notification."""
    steps = []

    async def call_through(options, function, *args, **kwargs):
        steps.append(options)
        # DBOS numbers the steps of a run from one.
        step_id = len(steps)
        monkeypatch.setattr("druks.durable.engine.get_step_id", lambda: step_id)
        return await function(*args, **kwargs)

    monkeypatch.setattr("druks.durable.engine.run_step", call_through)
    monkeypatch.setattr("druks.workflows._notify_account", AsyncMock())
    return steps


@pytest.fixture
async def summarize(druks_db, direct_steps):
    """The proof app's workflow, in the body of its run on a note."""
    note = await Note.create(body="A plan")
    run = await seed_run(druks_db, kind=Summarize.kind, subject=note)
    workflow = Summarize()
    workflow._workflow_id = run.id
    workflow._subject = note.identity
    workflow.subject = note
    token = current_workflow.set(workflow)
    yield workflow
    current_workflow.reset(token)


async def seed_note_agent_run(*, agent: str = "implement", model: str = "openai/gpt-5.5", **kwargs):
    """The one agent call of a run on a new note."""
    session = db_session()
    run = await seed_note_run(session, **kwargs)
    return await seed_call(session, run, agent, status="running", model=model)


class Answer(dict):
    """One page of a Slack answer, which iterates over itself and holds its data as the
    SDK's does."""

    @property
    def data(self) -> dict:
        return self

    def __aiter__(self):
        return self.pages()

    async def pages(self):
        yield self


@contextmanager
def confirmed_start() -> Iterator[None]:
    """Start each thing in the block as Druks does after the person confirms it."""
    token = current_start_confirmed.set(True)
    try:
        yield
    finally:
        current_start_confirmed.reset(token)
