import asyncio
import os
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg
import pytest
from conftest import connect_provider, make_agent_result, snapshot_apps
from druks.accounts.dependencies import current_account
from druks.accounts.enums import Role
from druks.accounts.models import Account, PersonalAccessToken
from druks.apps import loader
from druks.database import configure_session, get_session, session_scope
from druks.durable import AgentCall, Run, RunState, WorkflowError
from druks.durable.engine import configure_engine, get_dbos_client, init_dbos, launch, shutdown
from druks.harnesses.providers import AnthropicProvider
from druks.models import Base
from druks.registry import app_registry, get_instruction, get_workflow
from druks.sandbox.host import Host
from druks.settings import Settings, configure_settings, get_settings
from druks.testing import asgi_client, init_db
from druks.workflows import Workflow
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import NullPool, create_engine, insert, select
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
instructions:
  - name: scout
    prompt: >-
      Look at {{ record.repo }}.{% if workflow.answers %} Answers: {{ workflow.answers }}{% endif %}
    outputs:
      - {name: questions, type: text, many: true}
      - {name: copy, type: markdown}
records:
  - name: Peer
    fields:
      - name: repo
        type: text
        key: true
      - name: stars
        type: number
  - name: Product
    fields:
      - {name: repo, type: text, key: true}
      - {name: peers, type: Peer, many: true}
workflows:
  - name: watch_product
    record: Product
    steps:
      - {name: watch, run: "true"}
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
      - name: subject
        type: text
        optional: true
    steps:
      - name: look
        run: "true"
      - name: score
        run: "true"
  - name: research_peer
    record: Peer
    runs:
      onDemand: true
    needs: [stars]
    inputs:
      - {name: count, type: number, optional: true, default: 3}
      - name: stars
      - {name: repo, optional: true, default: getdruks/other}
    steps:
      - {name: research, run: "true"}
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

WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: count-open-peers
runs:
  onDemand: true
needs: [floor]
inputs:
  - {name: floor, type: text, optional: true, default: low}
steps:
  - {name: count, run: "true"}
"""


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
    (data_dir / "manifests" / "count-open-peers.yaml").write_text(WORKFLOW_FILE)
    configure_settings(Settings(database_url=URL, data_dir=data_dir))  # pyright: ignore[reportCallIssue]
    loader.load_installed_apps()
    workflow = get_workflow("run_peers.score_peer")

    class Scout(Workflow):
        """Calls the instruction of the App file once, at the level of the body, so that
        DBOS keeps its answer as a step result."""

        app = ""
        kind = "scout-peer"
        subject = workflow.subject

        async def run_multistep(self) -> dict:
            peer = await self.subject
            # The key of a row is its text, and ``repo`` is the key of Peer.
            return await get_instruction("run_peers.scout")(record={"repo": str(peer)})

    schema_engine = create_engine(URL)
    init_db(schema_engine)
    with Session(schema_engine, expire_on_commit=False) as session:
        session.add(Account(username="op@example.com", is_default=True))
        session.execute(insert(workflow.subject.__table__).values(repo="getdruks/druks"))
        peer = session.scalar(select(workflow.subject))
        session.commit()
    schema_engine.dispose()
    engine = create_async_engine(URL, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)
    # An earlier module can leave a client that it built on its own database.
    get_dbos_client.cache_clear()
    async with session_scope(engine):
        await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "token"}})
    init_dbos()
    await launch()
    try:
        yield SimpleNamespace(engine=engine, workflow=workflow, scout=Scout, peer=peer)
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


async def test_a_start_takes_the_inputs_as_one_mapping_or_as_keywords_never_both(runtime):
    with pytest.raises(WorkflowError, match="Pass one of them"):
        await runtime.workflow.start({"title": "Druks"}, subject=runtime.peer, depth=2)


async def test_a_run_takes_its_inputs_as_one_mapping_and_fails_at_its_first_step(runtime):
    # An input of a file can take the name of an argument of start().
    run_id = await runtime.workflow.start(
        {"title": "Druks", "subject": "Plans"}, subject=runtime.peer
    )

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


async def wait_for_the_end(engine, run_id):
    deadline = asyncio.get_event_loop().time() + 15
    while asyncio.get_event_loop().time() < deadline:
        async with get_session(engine) as session:
            run = await session.get(Run, run_id)
        if run and run.state in (RunState.FINISHED, RunState.FAILED, RunState.CANCELLED):
            return run
        await asyncio.sleep(0.1)
    raise AssertionError(f"The run {run_id} did not end.")


async def test_an_instruction_of_an_app_file_runs_and_its_answer_is_a_step_result(
    runtime, monkeypatch
):
    answer = {"questions": ["Which plan?"], "copy": "# Druks"}
    box = Host(record=SimpleNamespace(id="host-test", ssh_username="root"))  # type: ignore[arg-type]
    box.run_agent = AsyncMock(return_value=make_agent_result(answer, agent="run_peers.scout"))

    @asynccontextmanager
    async def ephemeral(self, *, idempotency_key=None, **_kwargs):
        yield box

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)

    @asynccontextmanager
    async def lease(self, *, host_id):
        yield

    monkeypatch.setattr("druks.sandbox.client.Client.lease", lease)

    run_id = await runtime.scout.start(subject=runtime.peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    # The prompt reads a value that this step does not have, and the value is empty.
    assert box.run_agent.await_args.kwargs["prompt"] == "Look at getdruks/druks."
    async with get_session(runtime.engine) as session:
        (call,) = await AgentCall.list_for_run(session, run_id)
    assert call.agent == "run_peers.scout"
    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    assert [step["output"] for step in steps if step["function_name"].endswith(".scout")] == [
        answer
    ]


async def test_a_remove_cancels_the_live_runs_of_the_row_and_of_its_listed_rows_then_deletes(
    runtime, monkeypatch
):
    async def wait(self, **inputs):
        await asyncio.Event().wait()

    watch = get_workflow("run_peers.watch_product")
    monkeypatch.setattr(watch, "run_multistep", wait)
    monkeypatch.setattr(runtime.workflow, "run_multistep", wait)
    products = watch.subject.__table__
    peers = runtime.workflow.subject.__table__
    async with get_session(runtime.engine) as session:
        product_id = await session.scalar(
            insert(products).values(repo="getdruks/druks").returning(products.c.id)
        )
        peer_id = await session.scalar(
            insert(peers)
            .values(repo="getdruks/drukbox", _product_id=product_id)
            .returning(peers.c.id)
        )
        await session.commit()
        product = await session.get(watch.subject, product_id)
        peer = await session.get(runtime.workflow.subject, peer_id)
    run_ids = [
        await watch.start(subject=product),
        await runtime.workflow.start({"title": "Druks"}, subject=peer),
    ]
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)

    async with asgi_client(api) as client:
        removed = await client.delete(f"/api/run_peers/actions/records/product/{product_id}")

    runs = [await wait_for_the_end(runtime.engine, run_id) for run_id in run_ids]
    assert removed.status_code == 204
    assert [(run.state, run.failure) for run in runs] == [
        (RunState.CANCELLED, "The Product was removed.")
    ] * 2
    async with get_session(runtime.engine) as session:
        assert not await session.scalar(select(peers.c.id).where(peers.c.id == peer_id))


async def test_a_start_with_no_body_runs_as_the_caller_with_the_defaults_and_once_per_row(
    runtime, monkeypatch
):
    started = []

    async def wait(self, **inputs):
        started.append(self.input.model_dump())
        await asyncio.Event().wait()

    research = get_workflow("run_peers.research_peer")
    monkeypatch.setattr(research, "run_multistep", wait)
    peers = research.subject.__table__
    async with get_session(runtime.engine) as session:
        caller = await Account.get_or_create(session, "caller@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=caller.id, name="start")
        peer_id = await session.scalar(
            insert(peers).values(repo="getdruks/start", stars=5).returning(peers.c.id)
        )
        await session.commit()
    api = FastAPI()
    loader.load(api)
    path = f"/api/run_peers/actions/records/peer/{peer_id}/workflows/research_peer/start"

    async with asgi_client(api) as client:
        first = await client.post(path, headers={"Authorization": f"Bearer {token}"})
        second = await client.post(path, headers={"Authorization": f"Bearer {token}"})

    deadline = asyncio.get_event_loop().time() + 15
    while not started and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    async with get_session(runtime.engine) as session:
        run = await session.get(Run, first.json())
        await research.cancel(await session.get(research.subject, peer_id))
    assert first.status_code == 202
    assert second.json() == first.json()
    assert run.account_id == caller.id
    # ``stars`` and ``repo`` are named like fields: the start requires neither, and the
    # field holds the value, not the default.
    assert started == [{"count": 3, "stars": None, "repo": None}]


async def test_a_start_of_a_workflow_file_runs_once_as_the_caller_with_no_record(runtime):
    async with get_session(runtime.engine) as session:
        caller = await Account.get_or_create(session, "files@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=caller.id, name="file")
        await session.commit()
    api = FastAPI()
    loader.load(api)
    path = "/api/workflows/count-open-peers/start"
    headers = {"Authorization": f"Bearer {token}"}

    async with asgi_client(api) as client:
        started = await client.post(path, headers=headers)
        refused = await client.post(path, json={"floor": ""}, headers=headers)

    await wait_for_the_end(runtime.engine, started.json())
    async with get_session(runtime.engine) as session:
        runs = (await session.scalars(select(Run).where(Run.kind == "count-open-peers"))).all()
    assert started.status_code == 202
    assert refused.status_code == 422
    assert [(run.id, run.account_id, run.subject_key) for run in runs] == [
        (started.json(), caller.id, None)
    ]


async def test_a_start_with_an_empty_need_is_refused_and_starts_no_run(runtime):
    research = get_workflow("run_peers.research_peer")
    peers = research.subject.__table__
    async with get_session(runtime.engine) as session:
        peer_id = await session.scalar(
            insert(peers).values(repo="getdruks/empty").returning(peers.c.id)
        )
        await session.commit()
        runs = select(Run.id).where(Run.kind == research.kind)
        before = (await session.scalars(runs)).all()
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)

    async with asgi_client(api) as client:
        refused = await client.post(
            f"/api/run_peers/actions/records/peer/{peer_id}/workflows/research_peer/start",
            json={"count": 2},
        )

    async with get_session(runtime.engine) as session:
        after = (await session.scalars(runs)).all()
    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "The workflow 'research_peer' cannot start, because these needs are empty: "
        "'stars'. Give each a value in the call or in the row, then start the workflow "
        "again."
    )
    assert after == before
