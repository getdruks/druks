import asyncio
import os
import sys
from types import SimpleNamespace

import psycopg
import pytest
from conftest import snapshot_apps
from druks.accounts.models import Account
from druks.apps import loader
from druks.database import configure_session, get_session
from druks.durable import Run, RunState
from druks.durable.engine import configure_engine, get_dbos_client, init_dbos, launch, shutdown
from druks.models import Base
from druks.registry import app_registry, get_workflow
from druks.settings import Settings, configure_settings, get_settings
from druks.testing import init_db
from pydantic import ValidationError
from sqlalchemy import NullPool, create_engine
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session

# A run of a workflow of an App file needs a launched engine: DBOS takes a workflow
# only before it starts, and only a real run writes its failure.

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = "druks_manifest_apps_durable_test"
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"

APP_FILE = """
apiVersion: druks/v1
kind: App
name: run_peers
records:
  - name: Peer
    fields:
      - name: repo
        type: text
        key: true
      - name: stars
        type: number
workflows:
  - name: score_peer
    record: Peer
    inputs:
      - name: title
        type: text
      - name: stars
        optional: true
      - name: depth
        type: number
        optional: true
    steps:
      - name: look
        run: "true"
      - name: score
        run: "true"
"""


def _pg_up() -> bool:
    try:
        psycopg.connect(f"{PG_BASE}/postgres", connect_timeout=2).close()
        return True
    except psycopg.Error:
        return False


pytestmark = [
    pytest.mark.skipif(not _pg_up(), reason="test Postgres not reachable"),
    pytest.mark.asyncio(loop_scope="module"),
]


@pytest.fixture(scope="module", autouse=True)
async def runtime(tmp_path_factory):
    """A launched engine on a database of its own, with the app of the App file above
    and one row of its record."""
    original_settings = get_settings()
    apps = dict(app_registry._items)
    restore_apps = snapshot_apps()
    tables = set(Base.metadata.tables)
    admin = psycopg.connect(f"{PG_BASE}/postgres", autocommit=True)
    admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    admin.execute(f"CREATE DATABASE {DB}")
    admin.close()

    data_dir = tmp_path_factory.mktemp("data")
    (data_dir / "manifests").mkdir()
    (data_dir / "manifests" / "run-peers.yaml").write_text(APP_FILE)
    configure_settings(Settings(database_url=URL, data_dir=data_dir))  # pyright: ignore[reportCallIssue]
    loader.load_installed_apps()
    workflow = get_workflow("run_peers.score_peer")

    schema_engine = create_engine(URL)
    init_db(schema_engine)
    with Session(schema_engine, expire_on_commit=False) as session:
        peer = workflow.subject(repo="getdruks/druks")
        session.add_all([Account(username="op@example.com", is_default=True), peer])
        session.commit()
    schema_engine.dispose()
    engine = create_async_engine(URL, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)
    # An earlier module can leave a client that it built on its own database.
    get_dbos_client.cache_clear()
    init_dbos()
    await launch()
    try:
        yield SimpleNamespace(engine=engine, workflow=workflow, peer=peer)
    finally:
        shutdown()
        await engine.dispose()
        configure_settings(original_settings)
        app_registry._items.clear()
        app_registry._items.update(apps)
        restore_apps()
        for name in set(Base.metadata.tables) - tables:
            Base.metadata.remove(Base.metadata.tables[name])
        for name in [name for name in sys.modules if name.startswith("druks_manifest_")]:
            del sys.modules[name]


async def test_a_start_is_refused_with_a_required_input_missing_or_a_wrong_type(runtime):
    with pytest.raises(ValidationError) as refused:
        await runtime.workflow.start(subject=runtime.peer, depth=2, stars="many")

    # ``stars`` has only a name, so it takes the type of the field ``stars``.
    assert {error["loc"][0] for error in refused.value.errors()} == {"title", "stars"}


async def test_a_run_fails_at_its_first_step_and_the_failure_names_the_step(runtime):
    run_id = await runtime.workflow.start(subject=runtime.peer, title="Druks")

    deadline = asyncio.get_event_loop().time() + 15
    while asyncio.get_event_loop().time() < deadline:
        async with get_session(runtime.engine) as session:
            run = await session.get(Run, run_id)
        if run and run.state == RunState.FAILED:
            break
        await asyncio.sleep(0.1)

    assert run.failure == (
        "The step 'look' of the workflow 'run_peers.score_peer' did not run. Druks "
        "cannot run a step of a manifest file yet."
    )
