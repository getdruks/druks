"""Runs of the workflows of an app server: DBOS runs them here, and a real app server their
steps."""

# A test takes a fixture of test_app_server as a parameter of the same name.
# ruff: noqa: F811

import asyncio
import json
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import psycopg
import pytest
import pytest_asyncio
import yaml
from blinker import default_namespace, signal
from conftest import (
    IDENTITY_HEADER,
    PINNED,
    answering,
    connect_provider,
    connect_service,
    fake_hosts,
    snapshot_apps,
    snapshot_webhooks,
)
from dbos import DBOS, WorkflowStatus
from dbos import error as dbos_error
from druks import doctor
from druks.accounts.context import (
    Delivery,
    current_account_id,
    current_delivery,
    current_start_confirmed,
)
from druks.accounts.enums import Role
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.models import Agent, AgentChannel
from druks.api import runs
from druks.app_server import actions, apps, events, routes
from druks.app_server import client as app_server_client
from druks.app_server.apps import connect_app_server
from druks.app_server.client import AppServerClient
from druks.app_server.copies import read_run_copies
from druks.app_server.exceptions import AppServerDownError
from druks.app_server.install import connection
from druks.app_server.models import Action, Receipt
from druks.app_server.runs import operations, steps
from druks.apps.loader import mount
from druks.chat.app import Chat
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.enums import MessageRole
from druks.chat.models import Conversation, Message
from druks.chat.workflows import ImproveInstructions
from druks.database import configure_session, get_session, session_scope
from druks.durable import AgentCall, Run, RunState
from druks.durable.dbos_state import latest_invocations, workflow_status
from druks.durable.engine import (
    apply_schedules,
    configure_engine,
    get_dbos_client,
    init_dbos,
    launch,
    shutdown,
    trigger_schedule,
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
from druks.manifests import constants as manifest_constants
from druks.manifests import spec, watchers
from druks.manifests.actions import enqueue_timer
from druks.manifests.constants import MAX_HOPS, TIMER_WORKFLOW
from druks.manifests.loader import declare_watcher
from druks.manifests.models import WatcherPosition
from druks.manifests.schemas import WorkflowRun
from druks.manifests.workflow_map import list_event_targets
from druks.manifests.workflow_pages import list_current_steps
from druks.mcp.server import create_mcp_app
from druks.notifications.exceptions import InvalidChoiceError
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
from druks.schedules.service import list_answer_names
from druks.secrets.datastructures import Audience
from druks.secrets.enums import IdentityStatus
from druks.secrets.models import VaultSecret
from druks.services import Connection
from druks.services.cal_com.webhooks import BookingCreated
from druks.services.cloudflare import Cloudflare
from druks.services.github import Github
from druks.services.github.exceptions import RepositoryNotFoundError
from druks.services.routes import set_connection_apps
from druks.settings import Settings, Urls, configure_settings, get_settings
from druks.signals import publish
from druks.teams.models import Team
from druks.testing import asgi_client, init_db, worker_name
from druks.user_settings.models import SettingsOverride
from druks.webhooks.deliveries import release_delivery
from druks.workflows import (
    Cause,
    Workflow,
    current_cause,
    current_workflow,
    register_workflows,
)
from druks.workspaces import RepoWorkspace
from fastapi import FastAPI, HTTPException
from httpx import Response
from sqlalchemy import NullPool, create_engine, delete, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session
from test_app_server import (  # noqa: F401 — the fixtures of the app server
    FILES,
    READ_ORDERS,
    SECRET,
    SURVEY,
    WATCH,
    app_server,
    apps_engine,
    counter,
    errand,
    get_environment,
    get_free_port,
    place,
    post,
    receiver,
    serve,
    stop,
    write_probe,
)
from uuid_utils.compat import uuid7
from web_pages import APPS, make_api

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_app_server_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture(scope="module")
def web() -> FastAPI:
    """The API of web, with the routes of the apps of the app server and no others."""
    return make_api()


@pytest.fixture(scope="module", autouse=True)
async def engine(app_server, apps_engine, tmp_path_factory, web):
    """A launched engine on a database of its own, with the workflows of ``app_server``."""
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
    restore_webhooks = snapshot_webhooks()
    with psycopg.connect(f"{PG_BASE}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {DB}")
    schema_engine = create_engine(URL)
    init_db(schema_engine)
    schema_engine.dispose()
    engine = create_async_engine(URL, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)
    web_apps_engine = create_async_engine(apps_engine.url, poolclass=NullPool)
    actions.configure_apps_engine(web_apps_engine)
    configure_settings(
        Settings(  # pyright: ignore[reportCallIssue]
            database_url=URL,
            data_dir=tmp_path_factory.mktemp("data"),
            identity={"mode": "header", "header": IDENTITY_HEADER},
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
    # The files of the app server use Gmail and Postiz, which no other app of the suite loads.
    services = dict(service_registry._items)
    service_registry.register(import_module("druks.services.gmail").Gmail)
    service_registry.register(import_module("druks.services.postiz").Postiz)
    # The process of the tests has the proof app installed, and the app server serves it too.
    app_registry._items.pop("field_notes", None)
    client = AppServerClient(app_server.url, release="r1", secret=SECRET)
    connect_app_server(web, client, app_server.call("GET", "/_druks/manifest").json())
    # Druks declares a watcher only when something takes its event, so the app server comes first.
    for file in (WATCH, READ_ORDERS):
        declare_watcher(spec.Watcher.model_validate(yaml.safe_load(file)))
    create_mcp_app(web)
    # The app server can come after the launch.
    register_workflows()
    try:
        yield engine
    finally:
        shutdown()
        actions.configure_apps_engine(None)
        watchers.configure_app_server(None)
        await web_apps_engine.dispose()
        await engine.dispose()
        configure_settings(original_settings)
        for registry, items in found:
            registry._items.clear()
            registry._items.update(items)
        restore_apps()
        restore_webhooks()
        # The app server has gone, so nobody can take an event.
        for name, topic in default_namespace.items():
            for listener in topic.receivers_for(name):
                if listener.__module__ == events.__name__:
                    topic.disconnect(listener)
        service_registry._items.clear()
        service_registry._items.update(services)
        for name in [name for name in sys.modules if name.startswith("druks_app_server_")]:
            del sys.modules[name]


async def start(
    engine, kind: str, subject: dict | None = None, account_id: str | None = None, **input_
) -> str:
    async with session_scope(engine):
        return await get_workflow(kind)._start(
            input_, subject=subject, subject_key="key", account_id=account_id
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
    # A process that stops takes its runs with it. Here they would go on in the new web.
    left = asyncio.all_tasks() - {asyncio.current_task()}
    for task in left:
        task.cancel()
    await asyncio.wait_for(asyncio.gather(*left, return_exceptions=True), 20)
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
            select(Event).where(Event.payload["run"].as_string() == run_id).order_by(Event.id)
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


async def test_an_operator_changes_the_settings_of_a_workflow_of_the_app_server(
    engine, client, counter, monkeypatch
):
    async with session_scope(engine) as session:
        await (await Account.get_or_create(session, "admin@example.com")).set_role(Role.ADMIN)
    client.headers[IDENTITY_HEADER] = "admin@example.com"

    async def save(**changes):
        body = {"workflowSettings": {"probe.tuned": changes}}
        return await client.patch("/api/settings/apps", json=body)

    async def read() -> dict:
        async with get_session(engine) as session:
            return await SettingsOverride.get_workflow_overrides(session, "probe.tuned")

    await save(size=None)
    saved = await save(times=50, unit="10")
    assert saved.status_code == 200, saved.text
    [probe] = [app for app in saved.json()["apps"] if app["name"] == "probe"]
    [tuned] = [each for each in probe["workflows"] if each["kind"] == "probe.tuned"]
    fields = {field["name"]: field for field in tuned["fields"]}
    assert (fields["times"]["value"], fields["times"]["default"]) == (50, 2)
    assert (fields["times"]["overridden"], fields["size"]["overridden"]) == (True, False)
    # The form sends the text of a choice, and the app server gives the value of the Literal.
    assert await read() == {"times": 50, "unit": 10}

    # Only the saved value of the other field makes this one too much.
    refused = await save(size=3)
    assert refused.status_code == 422
    reason = "size for each of the times is more than 100"
    assert refused.json()["detail"] == {"probe.tuned": {"size": reason}}
    unknown = await save(depth=3)
    assert (unknown.status_code, "no setting 'depth'" in unknown.json()["detail"]) == (422, True)

    down = AppServerClient(f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET)
    with monkeypatch.context() as outage:
        outage.setattr(get_workflow("probe.tuned"), "app_server", down)
        away = await save(times=None, size=4)
    assert (away.status_code, "no change is saved" in away.json()["detail"]) == (503, True)
    other_app_server = AppServerClient(
        get_workflow("probe.tuned").app_server.url, release="r1", secret=b"another"
    )
    with monkeypatch.context() as outage:
        outage.setattr(get_workflow("probe.tuned"), "app_server", other_app_server)
        assert (await save(size=1)).status_code == 502
    assert await read() == {"times": 50, "unit": 10}

    assert (await save(times=None, size=4)).status_code == 200
    run_id = await start(engine, "probe.tuned", counter.subject)
    await wait_for(engine, run_id, RunState.FINISHED)
    assert counter.read() == 80
    await save(size=None, unit=None)
    assert await read() == {}


@pytest_asyncio.fixture(loop_scope="module")
async def dials(engine, client):
    """The settings of ``dials``: ``save`` them as an admin does on the Settings page, and
    ``read`` what core stores."""

    async def save(**changes) -> object:
        return await client.patch("/api/settings/apps", json={"appSettings": {"dials": changes}})

    async def read() -> dict:
        async with get_session(engine) as session:
            return await SettingsOverride.get_app_overrides(session, "dials")

    async with session_scope(engine) as session:
        await (await Account.get_or_create(session, "admin@example.com")).set_role(Role.ADMIN)
    client.headers[IDENTITY_HEADER] = "admin@example.com"
    yield SimpleNamespace(save=save, read=read, app=get_app("dials"))
    async with session_scope(engine) as session:
        for field in ("level", "unit", "room"):
            await SettingsOverride.set_app_setting(session, "dials", field, None, is_secret=False)


async def test_each_part_of_an_app_of_the_app_server_reads_a_changed_setting(
    engine, client, apps_engine, dials
):
    assert (await client.get("/api/dials/reads/level")).json() == 1

    saved = await dials.save(level=5)

    assert saved.status_code == 200, saved.text
    assert (await client.get("/api/dials/reads/level")).json() == 5
    assert (await client.get("/api/dials/pages")).json()["title"] == "Level 5"
    board = await client.get("/api/dials/dial")
    assert "level 5" in board.text
    assert (await client.post("/_external/dials/turns", json={})).json() == {"level": 5}
    async with session_scope(engine):
        await publish("dials.turned")
    await wait_for_jobs()
    with apps_engine.connect() as connection:
        assert connection.scalars(text("SELECT level FROM dials_dial")).all() == [5]


async def test_a_step_reads_a_setting_that_changed_in_a_wait_and_the_body_the_old_one(
    engine, dials
):
    await dials.save(level=5)
    run_id = await start(engine, "dials.turn", {"type": "dial", "id": "1"})
    asked = await park(engine, run_id, "turned")
    await dials.save(level=7)
    await asked.resume()

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)

    assert await get_output(run) == {"before": 5, "step": 7, "body": 5}


async def test_an_app_of_the_app_server_reads_no_settings_of_another_app(engine):
    run = await run_to_end(engine, "dials.read_others")

    assert "The settings of the app software_factory are not available here" in run.failure


async def test_an_admin_changes_the_settings_of_an_app_of_the_app_server(client, dials):
    saved = await dials.save(level=5, unit="10", room="room-5")

    assert saved.status_code == 200, saved.text
    [entry] = [app for app in saved.json()["apps"] if app["name"] == "dials"]
    fields = {field["name"]: field for field in entry["settings"]}
    level = fields["level"]
    assert (level["label"], level["value"], level["default"]) == ("Level", 5, 1)
    # The form sends the text of a choice, and the app server gives the value of the Literal.
    stored = {"level": 5, "unit": 10, "room": "room-5"}
    assert await dials.read() == stored
    choices = await client.get("/api/settings/apps/choices?app=dials")
    assert [choice["value"] for choice in choices.json()["room"]] == ["", "hall", "room-5"]

    for changes, reason in (
        ({"level": 100}, "{'dials': {'level': 'Input should be less than 100'}}"),
        ({"room": "room-1"}, "'room-1' is not one of the listed choices"),
        ({"level": 13}, "{'dials': {'level': '13 of 10 is unlucky'}}"),
        ({"depth": 3}, "dials has no setting 'depth'"),
    ):
        refused = await dials.save(**changes)
        assert (refused.status_code, reason in str(refused.json()["detail"])) == (422, True), reason
    assert await dials.read() == stored


async def test_settings_that_the_app_server_cannot_check_do_not_change(client, dials, monkeypatch):
    await dials.save(level=5)
    # The error of the code can hold a secret, so the answer has only its type.
    failed = "The settings of the app dials failed: its own code raised ValueError"
    refused = await dials.save(level=66)
    assert (refused.status_code, failed in refused.json()["detail"]) == (502, True)
    assert "s3cret" not in refused.text
    assert await dials.read() == {"level": 5}
    await dials.save(level=77)
    for answer in (
        await dials.save(room="hall"),
        await client.get("/api/settings/apps/choices?app=dials"),
    ):
        assert (answer.status_code, failed in answer.json()["detail"]) == (502, True)

    down = AppServerClient(f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET)
    monkeypatch.setattr(dials.app, "app_server", down)
    for answer in (
        await dials.save(level=6),
        await dials.save(level=None),
        await client.get("/api/settings/apps/choices?app=dials"),
    ):
        assert (answer.status_code, "does not answer now" in answer.text) == (503, True)
    shown = (await client.get("/api/settings/apps")).json()["apps"]
    [entry] = [app for app in shown if app["name"] == "dials"]
    assert entry["settings"][0]["value"] == 77
    assert await dials.read() == {"level": 77}


async def test_the_tools_card_shows_and_saves_a_setting_of_an_app_of_the_app_server(
    engine, dials, monkeypatch
):
    api = make_api()
    mount(api, Chat, Chat.discover())
    async with session_scope(engine) as session:
        admin = await Account.get_or_create(session, "admin@example.com")
        onboarding = await Conversation.create_onboarding(session, account_id=admin.id)

    def describe(field: str, value: int | str) -> dict:
        return {
            "services": [{"slug": "github", "is_required": False, "purpose": "Read."}],
            "settings": [{"app": "dials", "field": field, "value": value}],
        }

    async def connect(field: str, value: int | str) -> Response:
        """Make the card, as the agent of the chat does."""
        headers = {CONVERSATION_HEADER: onboarding.id}
        return await client.put(
            "/api/chat/onboarding/tools", json=describe(field, value), headers=headers
        )

    async with asgi_client(api) as client:
        client.headers[IDENTITY_HEADER] = "admin@example.com"
        made = await connect("level", 13)
        assert made.status_code == 200, made.text
        too_high = await connect("level", 100)
        unknown = await connect("depth", 1)
        # Another setting of the card can bring the choice, so only the save checks it.
        assert (await connect("room", "room-9")).status_code == 200
        text_value = await connect("unit", "10")
        assert (text_value.status_code, "takes 10, and not '10'" in text_value.text) == (422, True)
        assert (too_high.status_code, "less than 100" in too_high.text) == (422, True)
        assert (unknown.status_code, "no setting depth" in unknown.text) == (422, True)

        cards = {}
        async with session_scope(engine) as session:
            conversation = await session.get_one(Conversation, onboarding.id)
            for level in (13, 9):
                call = {
                    "toolCallId": "connect",
                    "title": "mcp__druks__chat_connect",
                    "_meta": {"claudeCode": {"toolName": "mcp__druks__chat_connect"}},
                    "rawInput": describe("level", level),
                    "textOffset": 0,
                }
                card = await conversation.create_message(
                    session,
                    "Connect these.",
                    role=MessageRole.ASSISTANT,
                    tool_calls=[call],
                    harness="claude",
                )
                cards[level] = card.id

        async def save(level: int) -> Response:
            path = f"/api/chat/onboarding/tools/{cards[level]}/settings"
            return await client.put(path, json={"app": "dials", "field": "level"})

        unlucky = await save(13)
        assert (unlucky.status_code, unlucky.json()["detail"]) == (
            422,
            "level: 13 of 1 is unlucky",
        )
        with monkeypatch.context() as outage:
            down = AppServerClient(
                f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET
            )
            outage.setattr(dials.app, "app_server", down)
            assert (await save(9)).status_code == 503
            assert (await connect("level", 9)).status_code == 503
            shown = await client.get(f"/api/chat/pages/tools/{cards[9]}")
        assert await dials.read() == {}
        assert "Level: 9" in shown.text and "Saved" not in shown.text

        assert (await save(9)).status_code == 204
        assert await dials.read() == {"level": 9}
        assert "Saved" in (await client.get(f"/api/chat/pages/tools/{cards[9]}")).text


async def test_the_doctor_checks_the_settings_of_an_app_of_the_app_server(
    engine, dials, tmp_path, monkeypatch
):
    @asynccontextmanager
    async def get_engine(settings):
        yield engine

    monkeypatch.setattr(doctor, "_check_engine", get_engine)
    monkeypatch.setattr(doctor, "iter_apps", lambda: [dials.app])

    async def check() -> tuple[bool, str]:
        [result] = await doctor.check_apps(get_settings())
        return result.ok, result.detail

    assert await check() == (True, "coherent")
    async with session_scope(engine) as session:
        await SettingsOverride.set_app_setting(session, "dials", "level", 13, is_secret=False)
        await SettingsOverride.set_app_setting(session, "dials", "room", "attic", is_secret=False)
    assert await check() == (
        False,
        "Level: 13 of 1 is unlucky; room: 'attic' is not one of the listed choices",
    )
    down = AppServerClient(f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET)
    monkeypatch.setattr(dials.app, "app_server", down)
    is_ok, detail = await check()
    assert (is_ok, "check raised: ConnectError" in detail) == (False, True)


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
    # The gate ran its on_wait in the app server, one time.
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
def other_app_server(tmp_path, apps_engine, monkeypatch):
    """Starts an app server for ``probe.tuned`` and ``probe.leave``, always on one port."""
    write_probe(tmp_path / "site")
    port = get_free_port()
    client = AppServerClient(f"http://127.0.0.1:{port}", release="r1", secret=SECRET)
    for kind in ("probe.tuned", "probe.leave"):
        monkeypatch.setattr(get_workflow(kind), "app_server", client)
    database_url = apps_engine.url.render_as_string(hide_password=False)
    return lambda: serve(tmp_path, database_url, port)


async def test_a_run_goes_on_when_the_app_server_comes_back(
    engine, counter, other_app_server, caplog
):
    await set_size(engine, 1)
    with other_app_server() as app_server:
        app_server.put_files(FILES)
        run_id = await start(engine, "probe.tuned", counter.subject)
        # The first step finished, and the second one runs.
        await wait_for_count(counter, 2)
        app_server.process.kill()
        app_server.process.wait()
    with other_app_server() as app_server:
        async with asyncio.timeout(30):
            while "The app server has no files yet" not in caplog.text:
                await asyncio.sleep(0.05)
        app_server.put_files(FILES)
        await wait_for(engine, run_id, RunState.FINISHED)

    # Only the step that did not finish ran again.
    assert counter.read() == 3


async def test_an_app_server_that_does_not_come_back_fails_the_run_and_a_retry_goes_on(
    engine,
    counter,
    other_app_server,
    monkeypatch,
):
    monkeypatch.setattr(app_server_client, "GIVE_UP_SECONDS", 1)
    await set_size(engine, 1)
    with other_app_server() as app_server:
        app_server.put_files(FILES)
        run_id = await start(engine, "probe.tuned", counter.subject)
        await wait_for_count(counter, 2)
        app_server.process.kill()
        run = await wait_for(engine, run_id, RunState.FAILED)

    assert run.failure.startswith("The app server does not answer: ")

    with other_app_server() as app_server:
        app_server.put_files(FILES)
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


async def test_a_run_goes_on_in_an_app_server_of_another_release(engine, counter, monkeypatch):
    old_app_server = AppServerClient(
        f"http://127.0.0.1:{get_free_port()}", release="r0", secret=SECRET
    )
    workflow = get_workflow("probe.tuned")
    file_workflow = get_workflow("greet-new-person")
    with monkeypatch.context() as past:
        for each in (workflow, file_workflow):
            past.setattr(each, "app_server", old_app_server)
        run_id = await start(engine, "probe.tuned", counter.subject)
        file_run_id = await start(engine, "greet-new-person", person="Ada")
        for each in (run_id, file_run_id):
            await wait_for(engine, each, RunState.RUNNING)
    # Not before: a fast recovery would call the old app server.
    await restart()

    run = await wait_for(engine, run_id, RunState.FAILED, RunState.FINISHED)
    file_run = await wait_for(engine, file_run_id, RunState.FAILED, RunState.FINISHED)

    assert run.state == RunState.FINISHED, run.failure
    assert file_run.state == RunState.FINISHED, file_run.failure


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
    monkeypatch.setattr("druks.app_server.runs.instructions.resolve_override", override)
    return override


def list_prompts(hosts) -> list[str]:
    return [call.kwargs["prompt"] for call in hosts.run_agent.await_args_list]


async def list_calls(engine, run_id: str) -> list[AgentCall]:
    async with get_session(engine) as session:
        return await AgentCall.list_for_run(session, run_id)


async def answer_the_ask(engine, run: Run, control: str, answers: dict, note: str = "") -> None:
    """Answer as another person: the run is about a row that everyone sees."""
    async with session_scope(engine) as session:
        person = await Account.get_or_create(session, "other@example.com")
        run = await session.get(Run, run.id)
        reply = await validate_in_app_answer(
            session,
            run,
            account_id=person.id,
            control=control,
            answers=answers,
            edits={},
            note=note,
        )
        await run.resume(**reply)


@pytest.mark.parametrize(("note", "changed"), [("mail-1", {}), ("mail-2", {"note": "Note"})])
async def test_approve_compares_the_values_of_the_question_with_the_row_in_the_app_server(
    engine, errand, note, changed
):
    run_id = await start(engine, "errands.confirm", errand.subject)
    run = await wait_for(engine, run_id, RunState.PARKED, RunState.FAILED)
    assert run.state == RunState.PARKED, run.failure
    errand.execute(f"UPDATE errands_errand SET note = '{note}' WHERE id = :id")

    await answer_the_ask(engine, run, "continue", {})

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    [(approval,)] = errand.execute("SELECT approval FROM errands_errand WHERE id = :id")
    assert (approval["by"], approval["values"]) == ("other@example.com", {"note": "mail-1"})
    async with get_session(engine) as session:
        answer = await session.scalar(
            select(Event.payload["result"]).where(
                Event.payload["run"].astext == run_id, Event.payload.has_key("result")
            )
        )
    assert answer.get("changed_fields", {}) == changed


async def test_an_approval_that_the_app_server_cannot_check_leaves_the_question_open(
    engine, errand, monkeypatch
):
    run_id = await start(engine, "errands.confirm", errand.subject)
    run = await wait_for(engine, run_id, RunState.PARKED, RunState.FAILED)

    with monkeypatch.context() as away:
        away.setattr(AppServerClient, "_send", AsyncMock(side_effect=AppServerDownError("away")))
        with pytest.raises(InvalidChoiceError, match="The app errands does not answer now"):
            await answer_the_ask(engine, run, "continue", {})

    assert (await wait_for(engine, run_id, RunState.PARKED)).input_request
    await answer_the_ask(engine, run, "stop", {})
    await wait_for(engine, run_id, RunState.FINISHED)


async def test_a_channel_names_no_app_of_the_app_server(engine):
    assert "errands" in app_registry
    assert "errands" not in [app.name for app in AgentChannel.list_guest_apps()]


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


async def test_a_repository_overrides_a_prompt_of_the_app_server(engine, counter, hosts, override):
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


async def test_core_reads_a_secret_that_the_app_server_names(engine, counter, hosts, monkeypatch):
    run = await run_to_end(engine, "probe.deploy", counter.subject)
    assert run.state == RunState.FAILED
    assert "cloudflare" in run.failure

    with monkeypatch.context() as past:
        past.delitem(service_registry._items, "cloudflare")
        run = await run_to_end(engine, "probe.deploy", counter.subject)
    assert "Druks has no secret cloudflare.api_token" in run.failure


async def test_web_declares_the_instructions_and_the_sandbox_of_the_app_server(engine):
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
    # The chat that gets the outputs starts with the inputs, which only the app server can read.
    async with get_session(engine) as session:
        messages = await session.scalars(
            select(Message.body).where(Message.conversation_id == run.conversation_id)
        )
        assert any("acme/site" in body for body in messages)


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


async def list_shown_steps(client, run_id: str) -> list[dict]:
    answer = await client.get(f"/api/runs/{run_id}")
    assert answer.status_code == 200, answer.text
    return answer.json()["steps"]


async def test_the_page_of_a_run_shows_the_steps_of_its_file(
    engine, client, hosts, stop, set_app_server
):
    async def list_states(run_id: str) -> list[str]:
        return [step["state"] for step in await list_shown_steps(client, run_id)]

    hosts.run_agent, is_working = hang_once(answering({"text": "Two"}))
    run_id = await start(engine, "tours.plan", stop.subject)
    async with asyncio.timeout(30):
        await is_working.wait()
    not_reached = ["not_reached"] * 3
    assert await list_states(run_id) == ["finished", "running", *not_reached]
    async with session_scope(engine) as session:
        await (await session.get(Run, run_id)).cancel()
    assert await list_states(run_id) == ["finished", "cancelled", *not_reached]

    hosts.run_agent = answering({"text": "One"})
    run = await wait_for(
        engine, await start(engine, "tours.plan", stop.subject), RunState.PARKED, RunState.FAILED
    )
    at_review = ["finished", "finished", "skipped", "waiting", "not_reached"]
    assert await list_states(run.id) == at_review, run.failure
    [first_call] = await list_calls(engine, run.id)

    # The run does the steps from ``draft`` again.
    hosts.run_agent, is_working = hang_once(answering({"text": "Two"}))
    await answer_the_ask(engine, run, "request_changes", {}, note="Shorter.")
    async with asyncio.timeout(30):
        await is_working.wait()
    assert await list_states(run.id) == ["finished", "running", *not_reached]
    await restart()
    run = await wait_for(engine, run.id, RunState.PARKED, RunState.FAILED)

    set_app_server(get_free_port())
    pick, draft, absent, review, publish = await list_shown_steps(client, run.id)
    assert (pick["name"], pick["gave"]) == ("pick", {"text": "picked"})
    assert (draft["state"], draft["gave"]) == ("finished", {"text": "Two"})
    assert draft["agentCalls"] and first_call.id not in draft["agentCalls"]
    assert (absent["state"], absent["gave"]) == ("skipped", {})
    assert [review["state"], publish["state"]] == ["waiting", "not_reached"]


@pytest.fixture
async def guides(engine):
    """Two public agents and a private one."""
    async with get_session(engine) as session:
        owner_id = await session.scalar(select(Account.id).where(Account.is_default))
        agents = [
            Agent(
                name=name,
                slug=f"guide-{name.lower()}",
                description="Shows people around.",
                instructions="Be kind.",
                skills=[],
                services=[],
                harness="claude",
                model="anthropic/claude-opus-4-7",
                owner_id=owner_id,
                is_private=name == "Cy",
            )
            for name in ("Ada", "Bo", "Cy")
        ]
        session.add_all(agents)
        await session.commit()
    yield
    async with session_scope(engine) as session:
        await session.execute(delete(Agent).where(Agent.id.in_([agent.id for agent in agents])))


ADD_GROUP = "/api/tours/actions/records/group/add"


def refuse_agent(field: str, slug: str) -> str:
    return (
        f"'{field}' names '{slug}', which is not the slug of a public agent. Choose a public agent."
    )


def read_groups(apps_engine, title: str) -> list[tuple]:
    with apps_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT guide, helpers FROM tours_group WHERE title = :title"), {"title": title}
        )
        return [tuple(row) for row in rows]


async def test_a_person_gives_a_row_only_public_agents(
    engine, client, app_server, apps_engine, guides
):
    given = {"title": "Given", "guide": "guide-ada", "helpers": ["guide-ada", "guide-bo"]}
    added = await client.post(ADD_GROUP, json=given)
    assert added.status_code == 201, added.text
    # The run writes its inputs to the row, also after an edit.
    await wait_for(engine, added.json()["started"][0]["run"], RunState.FINISHED)
    edit = f"/api/tours/actions/records/group/{added.json()['id']}/edit"
    edited = await client.patch(edit, json={"guide": "guide-bo"})
    assert edited.status_code == 200, edited.text

    private = await client.post(ADD_GROUP, json={"title": "Private", "helpers": ["guide-cy"]})
    wrong = await client.patch(edit, json={"guide": "guide-dee"})

    assert (private.status_code, private.json()["detail"]) == (
        422,
        refuse_agent("helpers", "guide-cy"),
    )
    assert (wrong.status_code, wrong.json()["detail"]) == (422, refuse_agent("guide", "guide-dee"))
    assert read_groups(apps_engine, "Private") == []
    assert read_groups(apps_engine, "Given") == [("guide-bo", ["guide-ada", "guide-bo"])]

    paths = [
        "/api/tours/pages/group/add",
        f"/api/tours/pages/group/{added.json()['id']}?edit=true",
    ]
    web = await read_in_web(app_server, apps_engine, paths, "op@example.com")
    for path, (status, body) in zip(paths, web["answers"], strict=True):
        answer = await client.get(path)
        assert (answer.status_code, answer.json()) == (status, body), path
        assert "guide-bo" in answer.text and "guide-cy" not in answer.text


async def add_group(apps_engine, title: str) -> dict:
    with apps_engine.begin() as connection:
        id = connection.scalar(
            text(
                "INSERT INTO tours_group (title, helpers, created_at, updated_at) "
                "VALUES (:title, '[]', now(), now()) RETURNING id"
            ),
            {"title": title},
        )
    return {"type": "group", "id": str(id)}


async def test_a_step_saves_only_agents_that_are_public_at_that_time(
    engine, apps_engine, hosts, guides
):
    picked = printing({"guide": "guide-ada"}).return_value
    filled = printing({"shifts": [{"title": "Morning", "guide": "guide-ada"}]}).return_value
    hosts.script = AsyncMock(side_effect=[picked, filled])
    staffed = await run_to_end(engine, "tours.staff", await add_group(apps_engine, "Staffed"))
    assert staffed.state == RunState.FINISHED, staffed.failure

    async def answer(*args, **kwargs):
        if hosts.script.await_count == 1:
            return picked
        async with session_scope(engine) as session:
            await session.execute(
                update(Agent).where(Agent.slug == "guide-ada").values(is_private=True)
            )
        return filled

    hosts.script = AsyncMock(side_effect=answer)
    changed = await run_to_end(engine, "tours.staff", await add_group(apps_engine, "Changed"))

    assert changed.state == RunState.FAILED
    assert refuse_agent("guide", "guide-ada") in changed.failure
    assert read_groups(apps_engine, "Changed") == [("guide-ada", [])]
    with apps_engine.connect() as connection:
        shifts = connection.execute(text("SELECT title, guide FROM tours_shift")).all()
    assert [tuple(shift) for shift in shifts] == [("Morning", "guide-ada")]


async def test_an_event_saves_a_row_only_with_a_public_agent(engine, apps_engine, guides):
    review = {
        "repo": "acme/tours",
        "pr_number": 1,
        "action": "approved",
        "reviewer": "ada",
        "author_is_bot": False,
        "author_can_write": True,
        "is_latest_commit": True,
    }
    for slug in ("guide-ada", "guide-cy"):
        async with session_scope(engine):
            await publish("github.pr_review_submitted", body=f"By {slug}", branch=slug, **review)
    await wait_for_jobs()

    with apps_engine.connect() as connection:
        requests = connection.execute(text("SELECT title, guide FROM tours_request")).all()
    assert [tuple(row) for row in requests] == [("By guide-ada", "guide-ada")]


async def test_a_step_whose_call_gives_nothing_and_whose_write_fails_shows_as_failed(
    engine, client, guest, postiz, monkeypatch
):
    async def create_post(self, post: dict) -> None: ...

    postiz_client = import_module("druks.services.postiz.client").PostizClient
    monkeypatch.setattr(postiz_client, "create_post", create_post)

    run = await run_to_end(engine, "guests.hire", guest.guest)

    [hire] = await list_shown_steps(client, run.id)
    assert BO_IS_REFUSED in run.failure
    assert (hire["state"], hire["error"], hire["gave"]) == ("failed", run.failure, {})


async def test_the_step_of_a_called_workflow_shows_its_run(engine, client, guest):
    await guest.allow("bo@example.com")

    run = await run_to_end(engine, "guests.borrow", guest.guest)

    assert run.state == RunState.FINISHED, run.failure
    [called] = await list_runs(engine, "find-a-host")
    [borrow] = await list_shown_steps(client, run.id)
    assert [started["run"] for started in borrow["runs"]] == [called.id]
    assert (borrow["state"], borrow["gave"]) == ("finished", {"host": "bo@example.com"})


async def test_the_page_of_a_workflow_shows_the_step_that_a_run_is_at(
    engine, hosts, surveyor, monkeypatch
):
    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", AsyncMock(return_value=PINNED)
    )
    hosts.script = printing({})
    hosts.run_agent, is_working = hang_once(answering({"summary": "Small."}))
    run_id = await start(engine, "survey-a-repo", repo="acme/site")
    async with asyncio.timeout(30):
        await is_working.wait()
    run = WorkflowRun.model_validate(await wait_for(engine, run_id, RunState.RUNNING))
    manifest = spec.Workflow.model_validate(yaml.safe_load(SURVEY))

    assert await list_current_steps(manifest, [run]) == {run_id: "survey"}
    async with session_scope(engine) as session:
        await (await session.get(Run, run_id)).cancel()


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


async def test_a_stop_of_a_run_stops_the_workflow_file_that_it_called(engine, hosts):
    before = {run.id for run in await list_runs(engine, "test-a-person")}
    hosts.script, is_working = hang_once(printing({"grade": "A"}))
    run_id = await start(engine, "ask-for-a-test", person="op@example.com")
    async with asyncio.timeout(30):
        await is_working.wait()

    async with session_scope(engine) as session:
        await (await session.get(Run, run_id)).cancel(failure="Not now.")

    [called] = [r for r in await list_runs(engine, "test-a-person") if r.id not in before]
    called = await wait_for(engine, called.id, RunState.CANCELLED)
    assert called.failure == "Not now."
    retried = await retry(engine, await wait_for(engine, run_id, RunState.CANCELLED))
    assert await get_output(retried) == {"grade": "A"}, retried.failure
    # The stopped run and the run of the retry, and no other.
    assert len(await list_runs(engine, "test-a-person")) == len(before) + 2


async def test_a_retry_after_a_changed_step_of_a_called_workflow_starts_it_only_once(
    engine, hosts, monkeypatch
):
    before = len(await list_runs(engine, "test-a-person"))
    hosts.script = printing({"grade": "A"})
    request_next_answer = operations.request_next_answer

    async def meet_a_changed_step(run, request):
        if run.kind == "test-a-person":
            raise dbos_error.DBOSUnexpectedStepError(run.workflow_id, 1, "new", "old")
        return await request_next_answer(run, request)

    with monkeypatch.context() as changed:
        changed.setattr(operations, "request_next_answer", meet_a_changed_step)
        run = await run_to_end(engine, "ask-for-a-test", person="op@example.com")
    assert run.state == RunState.FAILED

    retried = await retry(engine, run)

    assert await get_output(retried) == {"grade": "A"}, retried.failure
    assert len(await list_runs(engine, "test-a-person")) == before + 2


async def test_a_retry_does_not_keep_a_changed_step_from_before_its_last_call(
    engine, counter, monkeypatch
):
    run = await run_to_end(engine, "probe.drift", counter.subject)
    ids = {
        step["function_name"]: step["function_id"]
        for step in await DBOS.list_workflow_steps_async(run.id)
    }
    # As when web replays the run and meets its first call again with another name.
    first = ids["probe.drift.0"]
    error = dbos_error.DBOSUnexpectedStepError(run.id, first, "new", "old")
    monkeypatch.setattr(Run, "get_step_change", AsyncMock(return_value=error))
    fork = AsyncMock(side_effect=DBOS.fork_workflow_async)
    monkeypatch.setattr(DBOS, "fork_workflow_async", fork)

    await retry(engine, run)

    # Without a changed step, the retry starts at the call after it.
    assert ids["probe.drift.1"] > fork.await_args.args[1] == first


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


@pytest_asyncio.fixture(loop_scope="module")
async def list_actions(apps_engine):
    """Reads the actions that core did not do yet."""

    def read() -> list[Action]:
        with Session(apps_engine) as session:
            return list(session.scalars(select(Action)))

    def clear() -> None:
        with Session(apps_engine) as session, session.begin():
            session.execute(delete(Action))

    yield read
    # A job that still runs can hold the lock of its action, and it needs this loop to end.
    await asyncio.to_thread(clear)


def save_action(
    apps_engine, account_id: str, op: str, name: str, fields: dict, *, minutes_ago: int = 2
) -> None:
    """Save an action that no run of web did."""
    with Session(apps_engine) as session, session.begin():
        session.add(
            Action(
                call_id="gone",
                app="probe",
                account_id=account_id,
                op=op,
                name=name,
                fields=fields,
                saved_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
            )
        )


def save_start(
    apps_engine, account_id: str, subject: dict, conversation_id: str | None = None
) -> str:
    run_id = str(uuid7())
    caller = {"conversation_id": conversation_id, "schedule_id": None, "schedule_item": None}
    fields = {
        "input": {},
        "subject": subject,
        "subject_key": "key",
        "account_id": None,
        "caller": caller,
    }
    save_action(apps_engine, account_id, "start", "probe.ask", fields | {"run_id": run_id})
    return run_id


async def enqueue_remaining(engine) -> None:
    async with session_scope(engine) as session:
        await actions.enqueue_remaining_actions(session)


async def wait_until(is_true) -> None:
    async with asyncio.timeout(30):
        while not is_true():
            await asyncio.sleep(0.05)


@pytest.fixture
async def account_id(engine) -> str:
    async with get_session(engine) as session:
        return await session.scalar(select(Account.id).where(Account.is_default))


async def act(engine, counter, what: str, **input_) -> Run:
    return await run_to_end(engine, "probe.act", id=int(counter.subject["id"]), what=what, **input_)


async def list_lines(engine, topic: str, subject: dict) -> list[Event]:
    async with get_session(engine) as session:
        return list(
            await session.scalars(
                select(Event).where(
                    Event.type == topic,
                    Event.subject_type == subject["type"],
                    Event.subject_id == str(subject["id"]),
                )
            )
        )


async def test_core_does_the_actions_of_a_step_before_the_run_goes_on(
    engine, counter, list_actions
):
    asked_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, asked_id, "password")
    run = await act(engine, counter, "password")
    assert run.state == RunState.FINISHED, run.failure
    asked = await wait_for(engine, asked_id, RunState.FINISHED, RunState.FAILED)
    assert await get_output(asked) == "sesame"

    cancelled_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, cancelled_id, "password")
    # A step that fails keeps its writes, so core does its actions too.
    run = await act(engine, counter, "cancel", is_failing=True)
    assert (run.state, run.failure) == (RunState.FAILED, "No more.")
    assert (await wait_for(engine, cancelled_id, RunState.CANCELLED)).failure == "enough"

    listening_id = await start(engine, "probe.listen", counter.subject)
    await wait_until_it_waits(listening_id, "checks")
    await act(engine, counter, "checks")
    heard = await wait_for(engine, listening_id, RunState.FINISHED, RunState.FAILED)
    assert await get_output(heard) == "green"
    assert list_actions() == []


async def wait_until_it_waits(run_id: str, topic: str) -> None:
    async with asyncio.timeout(15):
        while await DBOS.get_event_async(run_id, "waiting_on", timeout_seconds=0) != topic:
            await asyncio.sleep(0.05)


async def test_an_action_waits_for_the_app_server_that_declares_its_workflow(
    engine, counter, apps_engine, account_id, list_actions, monkeypatch
):
    items = get_app("probe").workflows._items
    asked = items.pop("probe.ask")
    monkeypatch.setattr(connection, "is_waiting_for_app_server", lambda: "probe.ask" not in items)
    try:
        run_id = save_start(apps_engine, account_id, counter.subject)
        await enqueue_remaining(engine)
        await asyncio.sleep(1)
        assert len(list_actions()) == 1
    finally:
        items["probe.ask"] = asked

    await park(engine, run_id, "password")
    await wait_until(lambda: not list_actions())


async def test_a_step_announces_and_publishes_to_the_subscribers_in_web(engine, counter):
    heard = []

    async def hear(sender, **facts) -> None:
        heard.append((sender, facts))

    with (
        signal("probe.acted").connected_to(hear),
        signal("probe.published").connected_to(hear),
    ):
        await act(engine, counter, "announce")
        await act(engine, counter, "publish")

    [line] = await list_lines(engine, "probe.acted", counter.subject)
    assert (line.app, line.payload) == ("probe", {"note": "hi"})
    subject = {"type": "counter", "id": int(counter.subject["id"])}
    assert heard == [
        ("probe.acted", {"subject": subject, "note": "hi"}),
        ("probe.published", {"note": "hi"}),
    ]
    run = await act(engine, counter, "object")
    assert "cannot save announce probe.published as JSON" in run.failure


async def test_a_refused_action_fails_the_run_and_a_retry_does_the_step_again(
    engine, counter, list_actions
):
    run = await act(engine, counter, "password")

    assert run.state == RunState.FAILED
    assert "parked on gate 'password'" in run.failure
    assert list_actions() == []

    asked_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, asked_id, "password")
    retried = await retry(engine, run)
    assert retried.state == RunState.FINISHED, retried.failure
    await wait_for(engine, asked_id, RunState.FINISHED)


async def test_an_app_server_that_stops_after_the_write_of_a_step_loses_no_action(
    engine, counter, other_app_server, list_actions
):
    listening_id = await start(engine, "probe.listen", counter.subject)
    await wait_until_it_waits(listening_id, "checks")
    with other_app_server() as app_server:
        app_server.put_files(FILES)
        run_id = await start(engine, "probe.leave", counter.subject)
        await wait_for_count(counter, 1)
        app_server.process.kill()
        app_server.process.wait()
    assert len(list_actions()) == 1
    with other_app_server() as app_server:
        app_server.put_files(FILES)
        # The step runs again, and finds nothing to do.
        await wait_for(engine, run_id, RunState.FINISHED)

    assert (await wait_for(engine, listening_id, RunState.CANCELLED)).failure == "left"


async def test_a_step_of_a_file_sets_a_timer_and_cancels_the_runs_of_a_removed_row(
    engine, place, list_actions, monkeypatch
):
    [(visit_id,)] = place.execute(
        "SELECT id FROM diary_visit WHERE _place_id = :id AND starts_at < now()"
    )
    cancel = AsyncMock(return_value=None)
    monkeypatch.setattr(get_workflow("diary.guide"), "_cancel", cancel)

    await run_to_end(engine, "diary.forget", place.subject)

    cancel.assert_awaited_once()
    assert cancel.await_args.args == ({"type": "visit", "id": visit_id},)
    assert cancel.await_args.kwargs["failure"] == "The visit was removed."

    await run_to_end(engine, "diary.postpone", place.subject)

    timer_id = f"druks.manifest_timer:diary.open:{place.subject['id']}:2099-01-05T08:00:00+00:00"
    assert (await DBOS.get_workflow_status_async(timer_id)).status == "DELAYED"
    assert list_actions() == []


OPEN = "diary.open"


def get_timer_id(place, time: datetime) -> str:
    return f"{TIMER_WORKFLOW}:{OPEN}:{place.subject['id']}:{time.astimezone(UTC).isoformat()}"


async def let_timer_go_off(
    engine, place, *, held: datetime, set_to: datetime, account_id: str | None = None
) -> list[Run]:
    """The runs that a timer for ``set_to`` started on the row, which holds ``held``."""
    place.execute(f"UPDATE diary_place SET opens_at = '{held.isoformat()}' WHERE id = :id")
    async with session_scope(engine) as session:
        await enqueue_timer(
            session,
            OPEN,
            row_id=place.subject["id"],
            time=set_to.astimezone(UTC).isoformat(),
            account_id=account_id,
        )
    handle = await DBOS.retrieve_workflow_async(get_timer_id(place, set_to))
    await handle.get_result()
    return await list_place_runs(engine, place)


async def list_place_runs(engine, place) -> list[Run]:
    async with get_session(engine) as session:
        return await Run.list_for_subject(
            session, subject_type="place", subject_id=str(place.subject["id"]), kind=OPEN
        )


async def test_a_timer_starts_a_run_as_the_account_that_wrote_the_time(engine, place):
    async with session_scope(engine) as session:
        writer = await Account.get_or_create(session, "writer@example.com")
        writer_id = writer.id
    passed = datetime.now(UTC) - timedelta(minutes=1)

    [run] = await let_timer_go_off(engine, place, held=passed, set_to=passed, account_id=writer_id)

    assert run.account_id == writer_id
    await wait_for(engine, run.id, RunState.FINISHED)
    assert place.execute("SELECT log FROM diary_place WHERE id = :id") == [("open",)]


async def test_a_timer_starts_nothing_when_the_row_holds_another_time(engine, place):
    passed = datetime.now(UTC) - timedelta(minutes=1)

    runs = await let_timer_go_off(engine, place, held=passed + timedelta(days=9), set_to=passed)

    assert runs == []


async def test_a_start_of_web_sets_the_timers_of_the_rows_that_hold_a_time_ahead(
    engine, place, account_id
):
    due = (datetime.now(UTC) + timedelta(seconds=4)).replace(microsecond=0)
    place.execute(f"UPDATE diary_place SET opens_at = '{due.isoformat()}' WHERE id = :id")

    await get_app("diary").on_startup()
    await get_app("diary").on_startup()

    await (await DBOS.retrieve_workflow_async(get_timer_id(place, due))).get_result()
    [run] = await list_place_runs(engine, place)
    assert run.account_id == account_id
    assert run.created_at >= due


async def test_a_start_that_core_refuses_to_a_timer_is_a_line_on_the_row(
    engine, place, monkeypatch, request
):
    monkeypatch.setattr(Account, "can_use_workflow", AsyncMock(return_value=False))
    passed = datetime.now(UTC) - timedelta(minutes=1)

    runs = await let_timer_go_off(engine, place, held=passed, set_to=passed)

    assert runs == []
    [line] = await list_lines(engine, "workflow.not_started", place.subject)
    assert (line.app, line.subject_key) == ("diary", request.node.name)
    assert line.payload["summary"].startswith(f"open on row {place.subject['id']}: ")


async def test_a_timer_fails_when_the_app_server_gives_no_answer(
    engine, place, monkeypatch, caplog
):
    monkeypatch.setattr(app_server_client, "GIVE_UP_SECONDS", 1)
    monkeypatch.setattr(app_server_client, "READ_SECONDS", 0.2)
    passed = datetime.now(UTC) - timedelta(minutes=1)
    # This app server takes a call and never answers it.
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"http://127.0.0.1:{silent.getsockname()[1]}"
        monkeypatch.setattr(
            get_workflow(OPEN), "app_server", AppServerClient(url, release="r1", secret=SECRET)
        )
        with pytest.raises(AppServerDownError):
            await let_timer_go_off(engine, place, held=passed, set_to=passed)

    assert await list_place_runs(engine, place) == []
    assert (
        f"started no run on the row {place.subject['id']}: no answer in 0.2 seconds" in caplog.text
    )


async def test_a_timer_waits_for_the_app_server_that_declares_its_workflow(
    engine, place, monkeypatch
):
    passed = datetime.now(UTC) - timedelta(minutes=1)
    items = get_app("diary").workflows._items
    opened = items.pop(OPEN)
    monkeypatch.setattr(connection, "is_waiting_for_app_server", lambda: OPEN not in items)

    async def connect() -> None:
        await asyncio.sleep(1)
        items[OPEN] = opened

    connected = asyncio.create_task(connect())
    try:
        [run] = await let_timer_go_off(engine, place, held=passed, set_to=passed)
    finally:
        await connected

    await wait_for(engine, run.id, RunState.FINISHED)


async def tick(engine, kind: str) -> str:
    """Fire one tick of the cron of ``kind`` now, and give its id when it ended."""
    async with session_scope(engine) as session:
        await apply_schedules(session)
    tick_id = await trigger_schedule(kind)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    return tick_id


async def read_tick(engine, kind: str) -> dict:
    """What the Schedules page shows of the last tick of ``kind``."""
    async with get_session(engine) as session:
        [invocation] = (await session.execute(latest_invocations([kind], limit=1))).all()
    return invocation.rows


@pytest.mark.parametrize(
    ("kind", "result"), [("diary.close", {"note": "closed"}), ("probe.nightly", "swept")]
)
async def test_the_tick_of_a_workflow_with_no_record_is_a_run(engine, account_id, kind, result):
    run = await wait_for(engine, await tick(engine, kind), RunState.FINISHED, RunState.FAILED)

    assert run.state == RunState.FINISHED, run.failure
    assert run.account_id == account_id
    # DBOS keeps no output for a tick, so this reads the last answer of the app server.
    steps = await DBOS.list_workflow_steps_async(run.id)
    calls = [step["output"] for step in steps if step["function_name"].startswith(f"{kind}.")]
    assert (calls[-1]["op"], calls[-1]["result"]) == ("done", result)


async def test_a_run_that_waits_goes_on_with_the_sandbox_of_the_new_version(
    engine, hosts, stop, monkeypatch
):
    get_template = AsyncMock(return_value="template-1")
    monkeypatch.setattr("druks.workflows.get_template_id", get_template)
    hosts.run_agent = answering({"text": "One"}, {"text": "Two"})
    run_id = await start(engine, "tours.plan", stop.subject)
    run = await wait_for(engine, run_id, RunState.PARKED, RunState.FAILED)
    assert run.state == RunState.PARKED, run.failure

    # An install puts another class in web.
    old = get_workflow("tours.plan")
    [tours] = [
        app for app in (await old.app_server.get_manifest())["apps"] if app["name"] == "tours"
    ]
    [plan] = [workflow for workflow in tours["workflows"] if workflow["kind"] == old.kind]
    sandbox = {"setup": "", "script": "make tools\n", "env": {"NEW": "1"}}
    workflows = get_app("tours").workflows
    workflows.remove(old)
    try:
        apps.declare_workflow(
            old.app_server, plan | {"sandbox": sandbox}, {"__module__": old.__module__}
        )
        await answer_the_ask(engine, run, "request_changes", {}, note="Shorter.")
        async with asyncio.timeout(30):
            while get_template.await_count < 2:
                await asyncio.sleep(0.05)
    finally:
        if new := get_workflow("tours.plan"):
            workflows.remove(new)
        workflows.register(old)

    first, second = [call.args[0].env for call in get_template.await_args_list]
    assert (first, second) == ({}, {"NEW": "1"})
    async with session_scope(engine) as session:
        await (await session.get(Run, run_id)).cancel()


async def test_a_run_of_a_tick_goes_on_in_an_app_server_of_another_release(engine, monkeypatch):
    old_app_server = AppServerClient(
        f"http://127.0.0.1:{get_free_port()}", release="r0", secret=SECRET
    )
    workflow = get_workflow("probe.nightly")
    async with session_scope(engine) as session:
        await apply_schedules(session)
    with monkeypatch.context() as past:
        past.setattr(workflow, "app_server", old_app_server)
        run_id = await trigger_schedule(workflow.kind)
        async with asyncio.timeout(30):
            while "run.context" not in [
                step["function_name"] for step in await DBOS.list_workflow_steps_async(run_id)
            ]:
                await asyncio.sleep(0.05)
    await restart()

    run = await wait_for(engine, run_id, RunState.FAILED, RunState.FINISHED)

    assert run.state == RunState.FINISHED, run.failure


INSPECT = "diary.inspect"


@pytest.fixture
def sites(apps_engine) -> Iterator[Callable[..., int]]:
    """Adds a row to the record that the cron of ``diary.inspect`` reads."""

    def add(repo: str, brief: str | None = "Look") -> int:
        with apps_engine.begin() as connection:
            return connection.scalar(
                text(
                    "INSERT INTO diary_site (repo, brief, created_at, updated_at) "
                    "VALUES (:repo, :brief, now(), now()) RETURNING id"
                ),
                {"repo": repo, "brief": brief},
            )

    yield add
    with apps_engine.begin() as connection:
        connection.execute(text("DELETE FROM diary_site"))


async def test_a_tick_starts_a_run_for_each_row_that_has_its_needs_and_a_new_commit(
    engine, sites, account_id, monkeypatch
):
    heads = {"acme/one": "a1", "acme/two": "b1"}
    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit",
        AsyncMock(side_effect=lambda repo: heads[repo]),
    )
    one, two = sites("acme/one"), sites("acme/two")
    empty = sites("acme/empty", brief=None)

    async def tick_and_finish() -> dict:
        await tick(engine, INSPECT)
        rows = await read_tick(engine, INSPECT)
        for entry in rows["started"]:
            run = await wait_for(engine, entry["run"], RunState.FINISHED, RunState.FAILED)
            assert run.state == RunState.FINISHED, run.failure
            assert run.account_id == account_id
        return rows

    first = await tick_and_finish()
    heads["acme/two"] = "b2"
    second = await tick_and_finish()

    assert [(entry["id"], entry["key"]) for entry in first["started"]] == [
        (one, "acme/one"),
        (two, "acme/two"),
    ]
    assert first["empty_needs"] == [{"id": empty, "key": "acme/empty", "needs": ["brief"]}]
    assert first["up_to_date"] == []
    assert [entry["id"] for entry in second["started"]] == [two]
    assert second["up_to_date"] == [{"id": one, "key": "acme/one", "version": "a1"}]


async def test_a_retry_reads_the_repository_that_a_person_corrected(
    engine, sites, apps_engine, monkeypatch
):
    reads = []

    async def get_public_head_commit(repo):
        reads.append(repo)
        if repo == "acme/wrong":
            raise RepositoryNotFoundError(repo, app="")
        return PINNED

    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", get_public_head_commit
    )
    site_id = sites("acme/wrong")
    run = await run_to_end(engine, INSPECT, {"type": "site", "id": site_id})
    assert run.state == RunState.FAILED
    assert "acme/wrong" in run.failure

    with apps_engine.begin() as connection:
        connection.execute(text("UPDATE diary_site SET repo = 'acme/right'"))
    retried = await retry(engine, run)

    assert retried.state == RunState.FINISHED, retried.failure
    assert reads[-1] == "acme/right"


async def test_a_tick_starts_a_row_with_an_owner_as_its_owner(engine, sites, monkeypatch):
    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", AsyncMock(return_value="a1")
    )
    async with session_scope(engine) as session:
        owner_id = (await Account.get_or_create(session, "site-owner@example.com")).id
    sites("acme/owned")
    read_rows = AppServerClient.read_tick_rows

    # The database of the app server has no sign-ins, which give a row its owner.
    async def read_owned_rows(self, kind):
        answer = await read_rows(self, kind)
        starts = [start | {"account": owner_id, "owner": owner_id} for start in answer["starts"]]
        return answer | {"starts": starts}

    monkeypatch.setattr(AppServerClient, "read_tick_rows", read_owned_rows)

    await tick(engine, INSPECT)

    [started] = (await read_tick(engine, INSPECT))["started"]
    run = await wait_for(engine, started["run"], RunState.FINISHED, RunState.FAILED)
    assert run.account_id == owner_id


async def test_an_operator_pauses_a_cron_of_the_app_server_and_changes_it(engine):
    async def change(**values) -> dict:
        async with session_scope(engine) as session:
            for field, value in values.items():
                await SettingsOverride.set_workflow_setting(
                    session, kind=INSPECT, field=field, value=value
                )
        async with session_scope(engine) as session:
            await apply_schedules(session)
        return await DBOS.get_schedule_async(INSPECT)

    changed = await change(schedule="0 0 2 1 *", schedule_enabled=False)
    restored = await change(schedule=None, schedule_enabled=None)

    assert (changed["schedule"], changed["status"]) == ("0 0 2 1 *", "PAUSED")
    assert (restored["schedule"], restored["status"]) == ("0 0 1 1 *", "ACTIVE")


async def test_a_tick_fails_when_the_app_server_gives_no_answer_and_the_next_one_runs(
    engine, sites, monkeypatch
):
    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", AsyncMock(return_value="a1")
    )
    site = sites("acme/late")
    down = AppServerClient(f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET)
    with monkeypatch.context() as outage:
        outage.setattr(app_server_client, "GIVE_UP_SECONDS", 1)
        outage.setattr(get_workflow(INSPECT), "app_server", down)
        with pytest.raises(AppServerDownError):
            await tick(engine, INSPECT)

    await tick(engine, INSPECT)

    [started] = (await read_tick(engine, INSPECT))["started"]
    assert started["id"] == site
    await wait_for(engine, started["run"], RunState.FINISHED)


@pytest.fixture
def stop_before_delete(monkeypatch):
    """Web stops after it did an action, and before it deletes the row."""
    hang, is_working = hang_once(actions._delete_action)
    monkeypatch.setattr(actions, "_delete_action", hang)
    return is_working


async def test_a_start_goes_on_after_a_stop_of_web_with_one_run_and_one_line(
    engine, counter, apps_engine, account_id, list_actions, stop_before_delete
):
    run_id = save_start(apps_engine, account_id, counter.subject)
    await enqueue_remaining(engine)
    await asyncio.wait_for(stop_before_delete.wait(), 20)

    await restart()
    # The task comes again before the row is gone.
    await enqueue_remaining(engine)
    await wait_until(lambda: not list_actions())

    await park(engine, run_id, "password")
    assert len(await list_lines(engine, "workflow.scheduled", counter.subject)) == 1


async def test_a_start_that_joined_a_run_starts_no_other_after_a_stop_of_web(
    engine, counter, apps_engine, account_id, list_actions, stop_before_delete
):
    live_id = await start(engine, "probe.ask", counter.subject)
    asked = await park(engine, live_id, "password")
    run_id = save_start(apps_engine, account_id, counter.subject)
    await enqueue_remaining(engine)
    await asyncio.wait_for(stop_before_delete.wait(), 20)
    await asked.resume(word="sesame")
    await wait_for(engine, live_id, RunState.FINISHED)

    await restart()
    await wait_until(lambda: not list_actions())

    async with get_session(engine) as session:
        assert not await session.get(Run, run_id)
    assert len(await list_lines(engine, "workflow.scheduled", counter.subject)) == 1


async def test_a_cancel_and_an_answer_reach_no_later_run_after_a_stop_of_web(
    engine, counter, list_actions, stop_before_delete
):
    first_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, first_id, "password")
    run_id = await start(engine, "probe.act", id=int(counter.subject["id"]), what="cancel")
    await asyncio.wait_for(stop_before_delete.wait(), 20)
    second_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, second_id, "password")

    await restart()

    await wait_for(engine, run_id, RunState.FINISHED)
    assert (await wait_for(engine, first_id, RunState.CANCELLED)).failure == "enough"
    assert (await park(engine, second_id, "password")).state == RunState.PARKED


async def test_an_answer_goes_on_after_a_stop_of_web(
    engine, counter, list_actions, stop_before_delete
):
    asked_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, asked_id, "password")
    run_id = await start(engine, "probe.act", id=int(counter.subject["id"]), what="password")
    await asyncio.wait_for(stop_before_delete.wait(), 20)
    # Nobody waits at the gate any more, and that is no refusal.
    await wait_for(engine, asked_id, RunState.FINISHED)

    await restart()

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure


async def test_a_late_action_reaches_no_run_that_started_after_it(
    engine, counter, apps_engine, account_id, list_actions
):
    asked_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, asked_id, "password")
    cancel = {"subject": counter.subject, "failure": "late"}
    save_action(apps_engine, account_id, "cancel", "probe.ask", cancel)
    answer = {"subject": counter.subject, "kind": "probe.ask", "reply": {"word": "late"}}
    save_action(apps_engine, account_id, "answer_gate", "password", answer)

    await enqueue_remaining(engine)
    await wait_until(lambda: not list_actions())

    assert (await park(engine, asked_id, "password")).state == RunState.PARKED


async def test_an_action_that_fails_gets_another_try_and_after_a_day_a_notification(
    engine, counter, apps_engine, account_id, list_actions, monkeypatch
):
    monkeypatch.setattr(actions, "_RETRIES", {})
    cancel = AsyncMock(side_effect=[RuntimeError("no database"), None])
    monkeypatch.setattr(get_workflow("probe.ask"), "_cancel", cancel)
    fields = {"subject": counter.subject, "failure": None}
    save_action(apps_engine, account_id, "cancel", "probe.ask", fields)

    await enqueue_remaining(engine)
    await wait_until(lambda: [action.tries for action in list_actions()] == [1])
    await enqueue_remaining(engine)
    await wait_until(lambda: not list_actions())
    assert cancel.await_count == 2

    cancel.side_effect = RuntimeError("no database")
    save_action(apps_engine, account_id, "cancel", "probe.ask", fields, minutes_ago=25 * 60)
    await enqueue_remaining(engine)
    await wait_until(lambda: not list_actions())

    async with get_session(engine) as session:
        notification = await session.scalar(
            select(Notification).where(
                Notification.account_id == account_id,
                Notification.reason == "app_server.action_failed",
            )
        )
    assert notification.body == (
        "Druks tried for a day and could not cancel the runs of probe.ask for the app probe: "
        "no database"
    )


async def test_an_action_waits_for_an_apps_database_that_is_away(
    engine, counter, apps_engine, account_id, list_actions, monkeypatch
):
    monkeypatch.setitem(actions._ROW_RETRIES, "interval_seconds", 0.01)
    fields = {"subject": counter.subject, "failure": None}
    save_action(apps_engine, account_id, "cancel", "probe.ask", fields)
    open_session = actions.get_session
    failures = iter(range(8))

    def fail(engine):
        # The first call is the read of the task.
        if next(failures, None):
            raise ConnectionError("away")
        return open_session(engine)

    monkeypatch.setattr(actions, "get_session", fail)

    await enqueue_remaining(engine)

    await wait_until(lambda: not list_actions())
    assert next(failures, None) is None


@pytest.fixture
async def client(engine, web):
    async with asgi_client(web) as client:
        client.headers[IDENTITY_HEADER] = "op@example.com"
        yield client


def list_posts(apps_engine, *titles: str) -> list[int]:
    with apps_engine.connect() as connection:
        return list(
            connection.scalars(
                text("SELECT id FROM bulletin_post WHERE title = ANY(:titles) ORDER BY id"),
                {"titles": list(titles)},
            )
        )


async def test_a_route_saves_its_rows_with_their_starts_and_a_failed_route_saves_neither(
    engine, client, apps_engine, receiver, list_actions, monkeypatch
):
    # Core does no action here, so the test reads what the app server saved.
    sent = AsyncMock(return_value=[])
    monkeypatch.setattr(routes, "do_actions", lambda actions: sent(actions))
    sent.side_effect = lambda actions: [{} for _ in actions]

    answer = await client.post(
        "/api/bulletin/posts/import", json={"titles": ["May", "June"], "address": receiver.url}
    )

    assert answer.status_code == 201, answer.text
    may, june = list_posts(apps_engine, "May", "June")
    saved = list_actions()
    assert [(each.op, each.name, each.fields["subject"]["id"]) for each in saved] == [
        ("start", "bulletin.deliver", may),
        ("start", "bulletin.deliver", june),
    ]
    assert [each.fields["run_id"] for each in saved] == list(answer.json().values())
    assert [each["id"] for each in sent.call_args.args[0]] == [each.id for each in saved]

    # The first title is new, so the route wrote its row and its start before it failed.
    answer = await client.post(
        "/api/bulletin/posts/import", json={"titles": ["July", "May"], "address": receiver.url}
    )

    assert (answer.status_code, answer.json()) == (
        409,
        {"error": "HTTP_409", "detail": "The post May exists."},
    )
    assert list_posts(apps_engine, "July") == []
    assert [each.id for each in list_actions()] == [each.id for each in saved]


ADD_POST = "/api/bulletin/actions/records/post/add"


async def test_a_person_adds_a_post_and_starts_edits_and_removes_it(
    engine, client, apps_engine, hosts, list_actions
):
    hosts.run_agent = answering({"text": "# Draft"}, agent="bulletin.draft")

    added = await client.post(ADD_POST, json={"title": "Autumn", "brief": "Leaves"})

    assert added.status_code == 201, added.text
    [post_id] = list_posts(apps_engine, "Autumn")
    [started] = added.json()["started"]
    assert (added.json()["id"], started["workflow"]) == (post_id, "write")
    await wait_for(engine, started["run"], RunState.PARKED)
    assert list_prompts(hosts) == ["Write the post Autumn from this brief: Leaves"]

    # The first start waits in line, and a second one joins it.
    path = f"/api/bulletin/actions/records/post/{post_id}"
    waiting = await client.post(f"{path}/workflows/write/start")
    joined = await client.post(f"{path}/workflows/write/start")
    assert (waiting.status_code, joined.status_code) == (202, 202), joined.text
    assert waiting.json()["id"] != started["run"]
    assert joined.json() == waiting.json()

    edited = await client.patch(f"{path}/edit", json={"brief": "Rain"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["message"] == "**Autumn** saved."

    removed = await client.delete(path)
    assert removed.status_code == 200, removed.text
    assert list_posts(apps_engine, "Autumn") == []
    for run_id in (started["run"], waiting.json()["id"]):
        cancelled = await wait_for(engine, run_id, RunState.CANCELLED)
        assert cancelled.failure == "The post was removed."
    assert list_actions() == []


async def test_the_errors_of_a_route_are_those_of_web(engine, client, apps_engine, hosts):
    hosts.run_agent = answering({"text": "# Draft"}, agent="bulletin.draft")
    added = await client.post(ADD_POST, json={"title": "Winter"})
    assert added.status_code == 201, added.text
    # A run that still works would take the answer of the agent from the next test.
    await wait_for(engine, added.json()["started"][0]["run"], RunState.PARKED)

    again = await client.post(ADD_POST, json={"title": "Winter"})
    empty = await client.post(ADD_POST, json={})
    unknown = await client.delete("/api/bulletin/actions/records/post/999999")

    assert (again.status_code, again.json()) == (
        409,
        {
            "error": "HTTP_409",
            "detail": "A post with the key 'Winter' exists. Give another key.",
        },
    )
    assert (empty.status_code, empty.json()) == (
        422,
        {
            "error": "VALIDATION_ERROR",
            "detail": [{"loc": ["body", "title"], "msg": "Field required", "type": "missing"}],
        },
    )
    assert (unknown.status_code, unknown.json()["error"]) == (404, "HTTP_404")
    assert len(list_posts(apps_engine, "Winter")) == 1


@pytest.fixture
def requests(monkeypatch):
    """The requests that core sent to the app server."""
    requests = []
    send_request = AppServerClient.send_route_request

    async def send(self, request: dict) -> dict:
        requests.append(request)
        return await send_request(self, request)

    monkeypatch.setattr(AppServerClient, "send_route_request", send)
    return requests


async def test_a_person_who_cannot_use_the_app_does_not_reach_the_app_server(
    engine, client, requests
):
    async with session_scope(engine) as session:
        team = Team(name="Editors", members=[], apps=["bulletin"])
        session.add(team)
        await Account.get_or_create(session, "reader@example.com")
    try:
        answer = await client.post(
            ADD_POST, json={"title": "Spring"}, headers={IDENTITY_HEADER: "reader@example.com"}
        )
    finally:
        async with session_scope(engine) as session:
            await session.delete(await session.get(Team, team.id))

    assert (answer.status_code, requests) == (403, []), answer.text


async def make_key(engine, account_id: str, **limits) -> str:
    async with session_scope(engine) as session:
        _, key = await PersonalAccessToken.create(
            session, account_id=account_id, name="test", **limits
        )
    return key


async def test_no_credential_of_the_caller_reaches_the_app_server(
    engine, client, account_id, requests
):
    key = await make_key(engine, account_id)
    async with session_scope(engine) as session:
        conversation = await Conversation.create(session, account_id=account_id)

    answer = await client.get(
        "/api/probe/reads/headers?q=a%20b",
        headers={
            "Authorization": f"Bearer {key}",
            "Cookie": "edge=secret-1",
            "Cf-Access-Jwt-Assertion": "secret-2",
            CONVERSATION_HEADER: conversation.id,
            "X-Color": "red",
        },
    )

    assert answer.status_code == 200, answer.text
    assert (answer.json()["color"], answer.json()["q"]) == ("red", "a b")
    [request] = requests
    names = {name for name, _ in request["headers"]}
    assert names == set(answer.json()["names"])
    assert names <= {"accept", "accept-language", "content-type", "host", "user-agent", "x-color"}
    sent = json.dumps(request)
    assert not [secret for secret in (key, "secret-1", "secret-2") if secret in sent]
    assert answer.headers["x-probe"] == "yes"
    assert "set-cookie" not in answer.headers


async def test_a_path_with_slashes_reaches_its_route(client):
    answer = await client.get("/api/probe/reads/files/a/b%20c")

    assert answer.json() == "a/b c"


async def test_a_key_of_one_tool_opens_no_other_route_of_the_app_server(
    engine, client, account_id, requests
):
    key = await make_key(engine, account_id, allowed_tools=["bulletin_list_post"])
    client.headers["Authorization"] = f"Bearer {key}"

    listed = await client.get("/api/bulletin/actions/records/post")
    assert (listed.status_code, len(requests)) == (200, 1), listed.text

    for path in (ADD_POST, "/api/bulletin/posts/import", "/api/workflows/greet-new-person/start"):
        answer = await client.post(path, json={})
        assert answer.status_code == 403, answer.text
    assert len(requests) == 1


async def test_core_checks_a_repository_a_user_and_a_sign_in_before_the_app_server(
    engine, client, requests, ana, monkeypatch
):
    async def get_repository(repo: str) -> dict:
        if repo.lower() == "acme/site":
            return {"full_name": "Acme/site"}
        raise RepositoryNotFoundError(repo, app="")

    monkeypatch.setattr(Github, "get_repository", get_repository)
    client.headers[IDENTITY_HEADER] = "ana@example.com"

    for name, body, reason in (
        ("survey-a-repo", {"repo": "acme/gone"}, "acme/gone"),
        ("test-a-person", {"person": "nobody"}, "no user of Druks has it"),
        (
            "open-a-mailbox",
            {"mailbox": "bob@example.com"},
            "You have no sign-in to gmail",
        ),
    ):
        answer = await client.post(f"/api/workflows/{name}/start", json=body)
        assert (answer.status_code, reason in answer.json()["detail"]) == (422, True), answer.text
    assert requests == []

    # GitHub gets no text that is no repository, and the app server says what is wrong with it.
    answer = await client.post("/api/workflows/survey-a-repo/start", json={"repo": "../../user"})
    assert (answer.status_code, answer.json()["error"]) == (422, "VALIDATION_ERROR")

    answer = await client.post(
        "/api/workflows/open-a-mailbox/start", json={"mailbox": "Ana@example.com"}
    )
    assert answer.status_code == 202, answer.text
    run = await wait_for(engine, answer.json()["id"], RunState.FINISHED, RunState.FAILED)
    async with session_scope(engine) as session:
        account = await Account.get_for_username(session, "ana@example.com")
        [sign_in] = await service_registry.get("gmail").list_for_account(account)
    assert await get_output(run) == {"opened": sign_in.id}


@pytest.fixture
async def conversation(engine, account_id):
    """A chat whose starts the person confirms."""
    async with session_scope(engine) as session:
        return await Conversation.create(session, account_id=account_id)


async def test_a_start_from_a_chat_writes_nothing_before_the_person_confirms_it(
    engine, client, apps_engine, hosts, list_actions, conversation, monkeypatch
):
    hosts.run_agent = answering({"text": "# Draft"}, agent="bulletin.draft")
    keep_start = AsyncMock()
    monkeypatch.setattr("druks.chat.service.keep_start", keep_start)
    client.headers[CONVERSATION_HEADER] = conversation.id

    refused = await client.post(ADD_POST, json={"title": "Harvest"})

    assert (refused.status_code, refused.json()["code"]) == (409, "START_CONFIRMATION_REQUIRED")
    keep_start.assert_awaited_once()
    assert (list_posts(apps_engine, "Harvest"), list_actions()) == ([], [])

    token = current_start_confirmed.set(True)
    try:
        added = await client.post(ADD_POST, json={"title": "Harvest"})
    finally:
        current_start_confirmed.reset(token)

    assert added.status_code == 201, added.text
    assert len(list_posts(apps_engine, "Harvest")) == 1
    keep_start.assert_awaited_once()
    [started] = added.json()["started"]
    run = await wait_for(engine, started["run"], RunState.PARKED)
    assert run.conversation_id == conversation.id


async def test_an_agent_that_names_no_chat_starts_nothing(
    engine, client, apps_engine, account_id, list_actions
):
    key = await make_key(engine, account_id, scoped_to="chat")
    client.headers["Authorization"] = f"Bearer {key}"

    answer = await client.post(ADD_POST, json={"title": "Orphan"})

    assert (answer.status_code, answer.json()["message"]) == (
        409,
        "Nothing started. Use this tool from a chat.",
    )
    assert (list_posts(apps_engine, "Orphan"), list_actions()) == ([], [])


async def test_a_start_goes_on_after_a_stop_of_web_when_its_chat_was_deleted(
    engine, counter, apps_engine, account_id, list_actions, stop_before_delete, conversation
):
    run_id = save_start(apps_engine, account_id, counter.subject, conversation.id)
    await enqueue_remaining(engine)
    await asyncio.wait_for(stop_before_delete.wait(), 20)
    async with session_scope(engine) as session:
        (await session.get(Conversation, conversation.id)).deleted_at = datetime.now(UTC)

    await restart()

    await wait_until(lambda: not list_actions())
    async with get_session(engine) as session:
        assert (await session.get(Run, run_id)).conversation_id == conversation.id


async def test_a_start_that_core_refuses_after_the_write_says_that_the_change_is_saved(
    client, apps_engine, list_actions, monkeypatch
):
    monkeypatch.setattr(Account, "can_use_workflow", AsyncMock(return_value=False))

    answer = await client.post(ADD_POST, json={"title": "Refused"})

    assert answer.status_code == 403, answer.text
    assert answer.json()["detail"].startswith(
        "The change is saved, and Druks did not start bulletin.write for the app bulletin: "
    )
    assert len(list_posts(apps_engine, "Refused")) == 1
    assert list_actions() == []


async def test_an_app_server_that_is_away_is_a_503_and_a_lost_answer_a_502(
    client, monkeypatch, requests
):
    monkeypatch.setattr(
        app_server_client.AppServerClient,
        "_send",
        AsyncMock(side_effect=AppServerDownError("gone")),
    )
    lost = await client.post(ADD_POST, json={"title": "Lost"})
    monkeypatch.undo()

    away_app_server = AppServerClient(
        f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET
    )
    with pytest.raises(HTTPException) as refused:
        await routes.send_or_refuse(away_app_server.send_route_request, get_app("bulletin"), {})

    assert (lost.status_code, len(requests)) == (502, 1)
    assert "The change can be saved already" in lost.json()["detail"]
    assert refused.value.status_code == 503


async def test_a_route_that_uses_what_only_core_has_says_so(client, app_server):
    for name, reason in (
        ("status", "The app server has no runs, so get_status()"),
        ("open", "The app server has no runs, so get_status()"),
        ("operators", "The app server has only the accounts and the sign-ins that a request names"),
        ("sign-ins", "The app server has only the accounts and the sign-ins that a request names"),
        ("grant", "The app server has only the accounts and the sign-ins that a request names"),
        ("stored", "The app server has no content of a file"),
        ("signed", "The app server has no content of a file"),
    ):
        logged = len(app_server.log.read_text())
        answer = await client.get(f"/api/probe/reads/{name}")
        assert (answer.status_code, answer.json()["error"]) == (500, "INTERNAL_ERROR")
        assert f"NotInAppServerError: {reason}" in app_server.log.read_text()[logged:]

    streamed = await client.get("/api/probe/reads/stream")
    assert (streamed.status_code, "streams its answer" in streamed.json()["detail"]) == (502, True)


async def test_a_route_reads_its_account_as_core_has_it_now(engine, client):
    client.headers[IDENTITY_HEADER] = "changed@example.com"
    found = []

    for role in (Role.MEMBER, Role.ADMIN):
        async with session_scope(engine) as session:
            (await Account.get_or_create(session, "changed@example.com")).role = role
        answer = await client.get("/api/probe/reads/account")
        found.append(answer.json())

    assert found == [
        {"username": "changed@example.com", "role": "member"},
        {"username": "changed@example.com", "role": "admin"},
    ]


async def test_a_run_reads_its_account_and_its_sign_in(engine, counter, ana):
    run = await run_to_end(engine, "probe.read_account", counter.subject)
    assert await get_output(run) == {"run": "op@example.com", "step": "op@example.com"}

    subject = {"type": Connection.subject_type, "id": ana.sign_in}
    run = await run_to_end(engine, "probe.read_sign_in", subject)
    assert await get_output(run) == "ana@example.com"


async def test_core_sends_what_its_last_answer_names(engine, ana, account_id):
    async with session_scope(engine):
        photo = await File.create(
            name="a.png", content_type="image/png", content=b"a", app="errands", uploaded_by=None
        )
    run = get_workflow("errands.read_mail")()
    run.account_id = account_id
    found = []

    for answer in (
        {"op": "sign_ins", "result": {"username": "ANA@example.com", "sign_ins": {}}},
        {"op": "sign_ins", "result": {"username": "", "sign_ins": {"gmail": ana.sign_in}}},
        {"op": "call", "result": {"id": photo.id, "name": "a.png"}},
        {"op": "call", "result": None},
    ):
        request = {"subject": None, "input": {}, "history": [answer]}
        async with get_session(engine) as session:
            copies = await read_run_copies(session, run, request)
        found.append(
            (
                {account["username"] for account in copies["accounts"]},
                [sign_in["id"] for sign_in in copies["sign_ins"]],
                [file["id"] for file in copies["files"]],
            )
        )

    owner, ana_name = "op@example.com", "ana@example.com"
    assert found == [
        ({owner, ana_name}, [], []),
        ({owner, ana_name}, [ana.sign_in], []),
        ({owner}, [], [photo.id]),
        ({owner}, [], []),
    ]


ADD_GUEST = "/api/guests/actions/records/guest/add"


async def test_a_row_holds_a_user_a_file_and_a_sign_in_of_core(
    engine, client, apps_engine, hosts, ana
):
    client.headers[IDENTITY_HEADER] = "ana@example.com"
    async with session_scope(engine):
        photo = await File.create(
            name="ana.png",
            content_type="image/png",
            content=b"png",
            app="guests",
            uploaded_by=None,
        )

    # The second person never called the app server before.
    async with session_scope(engine) as session:
        host = await Account.get_or_create(session, "Host@example.com")
    body = {"title": "Ana", "host": "host@example.com", "photo": photo.id}
    added = await client.post(ADD_GUEST, json=body)
    assert added.status_code == 201, added.text
    [started] = added.json()["started"]
    run = await wait_for(engine, started["run"], RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    assert await get_output(run) == {"line": "Hi Host@example.com"}
    mailbox = await client.post(
        "/api/guests/actions/records/mailbox/add", json={"mailbox": "ana@example.com"}
    )
    assert mailbox.status_code == 201, mailbox.text

    path = f"/api/guests/pages/guest/{added.json()['id']}"
    page = await client.get(path)
    assert "Host@example.com" in page.text and "ana.png" in page.text, page.text
    assert "ana@example.com" in (await client.get("/api/guests/pages/mailbox")).text

    # The file that a step saves is new to the app server.
    hosts.outputs["/work/new.png"] = b"new"
    hosts.script = printing({"photo": "/work/new.png"})
    subject = {"type": "guest", "id": str(added.json()["id"])}
    run = await run_to_end(engine, "guests.draw", subject)
    assert run.state == RunState.FINISHED, run.failure
    assert "new.png" in (await client.get(path)).text

    with apps_engine.connect() as connection:
        host_id, photo_id = connection.execute(
            text("SELECT host, photo FROM guests_guest WHERE title = 'Ana'")
        ).one()
        [(sign_in_id, secrets)] = connection.execute(
            text(
                "SELECT id, secrets FROM vault WHERE identity ->> 'email' = 'ana@example.com' "
                "AND id = :id"
            ),
            {"id": ana.sign_in},
        ).all()
    assert (host_id, sign_in_id) == (host.id, ana.sign_in)
    # Core has a refresh token in this row.
    assert bytes(secrets) == b""

    async with session_scope(engine):
        await File(id=photo_id).delete()
    assert "The file is gone." in (await client.get(path)).text


@pytest_asyncio.fixture
async def guest(engine, apps_engine, account_id):
    """A row for a guest and one for a party, and Bo, who cannot use the app."""
    async with session_scope(engine) as session:
        await Account.get_or_create(session, "bo@example.com")
        cy = await Account.get_or_create(session, "cy@example.com")
        # The runs have the account ``account_id``.
        members = [account_id, cy.id]
        team = await Team.create(session, name="Hosts", member_ids=members, apps=["guests"])
    subjects = {}
    with apps_engine.begin() as connection:
        for kind in ("guest", "party"):
            row_id = connection.scalar(
                text(
                    f"INSERT INTO guests_{kind} (title, created_at, updated_at) "
                    "VALUES ('Bo', now(), now()) RETURNING id"
                )
            )
            subjects[kind] = {"type": kind, "id": str(row_id)}

    def read(query: str) -> list:
        with apps_engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(query))]

    async def allow(*usernames: str) -> None:
        async with session_scope(engine) as session:
            accounts = [await Account.get_for_username(session, name) for name in usernames]
            await (await session.get(Team, team.id)).replace(
                session,
                name=team.name,
                member_ids=[account_id, *(account.id for account in accounts)],
                apps=team.apps,
            )

    yield SimpleNamespace(**subjects, read=read, allow=allow)
    with apps_engine.begin() as connection:
        for table in ("seat", "party", "guest"):
            connection.execute(text(f"DELETE FROM guests_{table}"))
    async with session_scope(engine) as session:
        await session.delete(await session.get(Team, team.id))


BO_IS_REFUSED = (
    "'host' gives the user 'bo@example.com', who cannot use the app 'guests'. Ask an admin to "
    "add the account to a team that lists the app, or give another user."
)
READ_HOST = (
    "SELECT username FROM guests_guest JOIN accounts ON accounts.id = host WHERE title = 'Bo'"
)


@pytest.mark.parametrize("name", ["invite", "suggest", "borrow"])
async def test_a_step_writes_a_user_only_when_core_lets_the_user_use_the_app(
    engine, hosts, guest, name
):
    hosts.script = printing({"host": "bo@example.com"})
    hosts.run_agent = answering({"person": "bo@example.com"})

    run = await run_to_end(engine, f"guests.{name}", guest.guest)

    assert run.state == RunState.FAILED
    assert run.failure.endswith(f"wrote no field: {BO_IS_REFUSED}")
    assert guest.read(READ_HOST) == []

    # A retry asks core again.
    await guest.allow("bo@example.com")
    retried = await retry(engine, run)
    assert retried.state == RunState.FINISHED, retried.failure
    assert guest.read(READ_HOST) == [("bo@example.com",)]


async def test_a_retry_after_an_output_that_does_not_fill_keeps_the_answer_of_the_agent(
    engine, hosts
):
    hosts.run_agent = answering({"mark": "high"})

    run = await run_to_end(engine, "guests.grade")
    assert "filled a value that does not fit its output: points" in run.failure
    retried = await retry(engine, run)

    assert retried.failure == run.failure
    assert hosts.run_agent.await_count == 1


async def test_a_row_of_a_list_keeps_a_user_who_lost_the_app(engine, hosts, guest):
    seats = "SELECT name, username, note FROM guests_seat JOIN accounts ON accounts.id = host"
    hosts.script = printing({"seats": [{"name": "A", "host": "cy@example.com"}]})
    run = await run_to_end(engine, "guests.seat", guest.party)
    assert run.state == RunState.FINISHED, run.failure

    await guest.allow()
    hosts.script = printing({"seats": [{"name": "A", "host": "cy@example.com", "note": "late"}]})
    run = await run_to_end(engine, "guests.seat", guest.party)
    assert run.state == RunState.FINISHED, run.failure
    assert guest.read(seats) == [("A", "cy@example.com", "late")]

    hosts.script = printing({"seats": [{"name": "B", "host": "bo@example.com"}]})
    run = await run_to_end(engine, "guests.seat", guest.party)
    assert run.failure.endswith(f"saved no row of 'seats': {BO_IS_REFUSED}")
    assert guest.read(seats) == [("A", "cy@example.com", "late")]


async def test_a_step_does_not_write_a_file_that_someone_deleted(engine, apps_engine, hosts, guest):
    async with session_scope(engine):
        photo = await File.create(
            name="a.png", content_type="image/png", content=b"a", app="guests", uploaded_by=None
        )
    stored = {"id": photo.id, "name": "a.png", "size": 1, "content_type": "image/png"}
    hosts.script = printing({"host": "cy@example.com", "photo": stored})
    run = await run_to_end(engine, "guests.invite", guest.guest)
    assert run.state == RunState.FINISHED, run.failure

    # The copy in the app server is older than the delete.
    async with session_scope(engine):
        await photo.delete()
    with apps_engine.begin() as connection:
        connection.execute(text("UPDATE guests_guest SET photo = NULL WHERE title = 'Bo'"))
    run = await run_to_end(engine, "guests.invite", guest.guest)

    assert f"'photo' gives the file '{photo.id}', and the app 'guests' has no such" in run.failure
    assert guest.read("SELECT photo FROM guests_guest WHERE title = 'Bo'") == [(None,)]


async def add_rows(apps_engine, account_id: str) -> SimpleNamespace:
    """A row of ``probe`` with an owner, and one with none."""
    with apps_engine.begin() as connection:
        diary_id, counter_id = [
            connection.scalar(text(f"INSERT INTO {into} RETURNING id"), {"owner": account_id})
            for into in (
                "probe_diary (owner_id, created_at, updated_at) VALUES (:owner, now(), now())",
                "probe_counter (count, created_at, updated_at) VALUES (3, now(), now())",
            )
        ]
    return SimpleNamespace(diary_id=diary_id, counter_id=counter_id)


async def read_in_web(app_server, apps_engine, paths: list[str], username: str) -> dict:
    """What a web process with the apps in it answers to ``paths``, and its tools."""
    given = {
        "files": FILES,
        "rows_url": apps_engine.url.render_as_string(hide_password=False),
        "paths": paths,
        "headers": {IDENTITY_HEADER: username},
    }
    ended = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "web_pages"],
        env=get_environment(app_server.log.parent, URL),
        input=json.dumps(given),
        capture_output=True,
        text=True,
    )
    assert ended.returncode == 0, ended.stderr
    return json.loads(ended.stdout.splitlines()[-1])


async def test_the_pages_the_boards_and_the_counts_are_those_of_web(
    engine, client, app_server, apps_engine, hosts, place, errand, account_id
):
    hosts.run_agent = answering({"text": "# Draft"}, agent="bulletin.draft")
    rows = await add_rows(apps_engine, account_id)
    added = await client.post(ADD_POST, json={"title": "Compared", "brief": "Same"})
    post_id = added.json()["id"]
    await wait_for(engine, added.json()["started"][0]["run"], RunState.PARKED)
    failed = await run_to_end(engine, "diary.refuse", place.subject)
    assert failed.state == RunState.FAILED
    asking = await start(engine, "probe.converse", {"type": "counter", "id": str(rows.counter_id)})
    await park(engine, asking, "review")
    hosts.script = printing({"chart": None})
    await run_to_end(engine, "errands.chart")
    paths = [
        "/api/bulletin/pages",
        "/api/bulletin/pages/post/add",
        f"/api/bulletin/pages/post/{post_id}",
        f"/api/bulletin/pages/post/{post_id}?edit=true",
        "/api/bulletin/pages/post/999999",
        "/api/bulletin/pages/post/word",
        "/api/bulletin/pages/nothing",
        "/api/bulletin/post",
        f"/api/bulletin/post/{post_id}",
        "/api/bulletin/post/999999",
        "/api/diary/pages",
        "/api/diary/pages/place",
        f"/api/diary/pages/place/{place.subject['id']}",
        f"/api/diary/pages/place/{place.subject['id']}/visits",
        "/api/errands/pages",
        f"/api/errands/pages/errand/{errand.subject['id']}",
        "/api/probe/pages",
        f"/api/probe/pages/counters/{rows.counter_id}?note=a%20b",
        "/api/probe/pages/counters/999999",
        "/api/probe/counter",
        f"/api/probe/counter/{rows.counter_id}",
        "/api/probe/diary",
        f"/api/probe/diary/{rows.diary_id}",
        "/api/inbox/waiting",
        "/api/apps",
        "/api/settings/apps",
    ]

    for username in ("op@example.com", "second@example.com"):
        expected = (await read_in_web(app_server, apps_engine, paths, username))["answers"]

        for path, (status, body) in zip(paths, expected, strict=True):
            answer = await client.get(path, headers={IDENTITY_HEADER: username})
            found = answer.json()
            if path == "/api/settings/apps":
                body, found = body["apps"], found["apps"]
            if path in ("/api/apps", "/api/settings/apps"):
                body, found = (
                    {app["name"]: app for app in roster if app["name"] in APPS}
                    for roster in (body, found)
                )
                assert set(found) == set(APPS) if path == "/api/apps" else "probe" in found
            assert (answer.status_code, found) == (status, body), (username, path)
        if username == "op@example.com":
            # The pages hold a question, a failure and a status to compare.
            pages = json.dumps(expected)
            assert "Draft" in pages and "is closed." in pages
            overview = expected[paths.index("/api/errands/pages")][1]
            assert '"Recent"' in json.dumps(overview)
            counts = expected[paths.index("/api/inbox/waiting")][1]
            assert counts["byPage"]["/bulletin/post"] and counts["byApp"]["probe"]


@pytest.fixture
def set_app_server(monkeypatch):
    """Give the apps of the app server another address."""

    def set_url(port: int) -> None:
        other = AppServerClient(f"http://127.0.0.1:{port}", release="r1", secret=SECRET)
        for name in APPS:
            monkeypatch.setattr(get_app(name), "app_server", other)

    return set_url


@pytest.mark.parametrize("is_silent", [False, True])
async def test_an_app_whose_app_server_does_not_answer_shows_no_counts_and_says_so(
    engine, client, hosts, set_app_server, monkeypatch, is_silent
):
    hosts.run_agent = answering({"text": "# Draft"}, agent="bulletin.draft")
    added = await client.post(ADD_POST, json={"title": f"Away {is_silent}"})
    await wait_for(engine, added.json()["started"][0]["run"], RunState.PARKED)
    before = (await client.get("/api/inbox/waiting")).json()
    monkeypatch.setattr(app_server_client, "COUNT_SECONDS", 0.2)
    monkeypatch.setattr(app_server_client, "READ_SECONDS", 0.2)

    # The silent app server takes a call and never answers it.
    with socket.create_server(("127.0.0.1", 0)) as silent:
        set_app_server(silent.getsockname()[1] if is_silent else get_free_port())
        counts = await client.get("/api/inbox/waiting")
        page = await client.get("/api/bulletin/pages")
        board = await client.get("/api/bulletin/post")

    assert before["byPage"]["/bulletin/post"]
    assert counts.status_code == 200, counts.text
    assert (counts.json()["total"], counts.json()["byPage"]) == (before["total"], {})
    for answer in (page, board):
        assert answer.status_code == 503
        assert answer.json()["detail"].startswith("The app bulletin does not answer now.")


async def test_a_page_that_reads_the_runs_says_that_the_app_server_has_none(client, counter):
    answer = await client.get(f"/api/probe/pages/counters/{counter.subject['id']}/state")

    assert answer.status_code == 500
    assert "The app server has no runs, so get_status()" in answer.text


async def test_the_activity_of_a_row_and_of_a_sign_in_is_that_of_web(
    engine, client, app_server, apps_engine, hosts, stop, ana, account_id
):
    rows = await add_rows(apps_engine, account_id)
    counter = {"type": "counter", "id": str(rows.counter_id)}
    for kind, subject in [
        ("probe.recover", counter),
        ("probe.raise", counter),
        ("probe.read_diary", {"type": "diary", "id": str(rows.diary_id)}),
        ("probe.read_sign_in", {"type": Connection.subject_type, "id": ana.sign_in}),
    ]:
        await run_to_end(engine, kind, subject)
    hosts.run_agent = answering({"text": "One"})
    asking = await start(engine, "tours.plan", stop.subject)
    run = await wait_for(engine, asking, RunState.PARKED, RunState.FAILED)
    await answer_the_ask(engine, run, "continue", {})
    await wait_for(engine, run.id, RunState.FINISHED, RunState.FAILED)
    hosts.run_agent = AsyncMock(side_effect=HarnessTimeoutError("No answer."))
    failed = await run_to_end(engine, "tours.plan", stop.subject)
    state = f"/api/probe/pages/counters/{rows.counter_id}/state?activity=true"
    paths = [
        f"/api/tours/pages/stop/{stop.subject['id']}",
        f"/api/tours/pages/stop/{stop.subject['id']}/activity",
        f"/api/tours/pages/route/{stop.route_id}",
        state,
        f"{state}&sign_in={ana.sign_in}",
        f"{state}&sign_in=unknown",
    ]

    seen = []
    for username in ("op@example.com", "ana@example.com"):
        expected = (await read_in_web(app_server, apps_engine, paths, username))["answers"]
        for path, (status, body) in zip(paths, expected, strict=True):
            answer = await client.get(path, headers={IDENTITY_HEADER: username})
            assert (answer.status_code, answer.json()) == (status, body), (username, path)
        seen.append([json.dumps(body) for _, body in expected])

    (row_page, activity, _, counters, sign_in, unknown), (*_, for_ana, own_sign_in, _) = seen
    assert "What happened" in row_page and failed.failure in row_page
    assert "other@example.com approved the place to stop." in activity
    assert "Read the diary." in counters and "Read the diary." not in for_ana
    assert "Read the mail." in own_sign_in
    assert "Read the mail." not in sign_in and '"lines": []' in unknown


@pytest.fixture
async def inbox_rows(engine, client, apps_engine, hosts, stop, ana, account_id):
    """An open question and an answered one on a row in a list, and the failures of two rows
    with an owner and of a row that a person then deleted."""
    for answer in ("continue", None):
        hosts.run_agent = answering({"text": "One"})
        run_id = await start(engine, "tours.plan", stop.subject)
        run = await wait_for(engine, run_id, RunState.PARKED, RunState.FAILED)
        assert run.state == RunState.PARKED, run.failure
        if answer:
            await answer_the_ask(engine, run, answer, {})
            await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    added = await client.post(
        "/api/guests/actions/records/mailbox/add",
        json={"mailbox": "ana@example.com"},
        headers={IDENTITY_HEADER: "ana@example.com"},
    )
    assert added.status_code == 201, added.text
    mailbox = {"type": "mailbox", "id": str(added.json()["id"])}
    async with get_session(engine) as session:
        owner = await Account.get_for_username(session, "ana@example.com")
    diary = {"type": "diary", "id": str((await add_rows(apps_engine, account_id)).diary_id)}
    for kind, subject, input_ in [
        # The account sees its own run, and not the row of the other person.
        ("guests.lock", mailbox, {"account_id": account_id}),
        ("guests.lock", mailbox, {"account_id": owner.id}),
        ("probe.read_diary", diary, {"is_locked": True}),
        ("tours.close", {"type": "route", "id": str(stop.route_id)}, {}),
    ]:
        failed = await run_to_end(engine, kind, subject, **input_)
        assert failed.state == RunState.FAILED
    with apps_engine.begin() as connection:
        lost = connection.scalar(
            text(
                "INSERT INTO tours_route (title, created_at, updated_at) "
                "VALUES ('Lost', now(), now()) RETURNING id"
            )
        )
    await run_to_end(engine, "tours.close", {"type": "route", "id": str(lost)})
    with apps_engine.begin() as connection:
        connection.execute(text("DELETE FROM tours_route WHERE id = :id"), {"id": lost})
    yield SimpleNamespace(mailbox=mailbox, diary=diary, lost=str(lost))
    with apps_engine.begin() as connection:
        connection.execute(text("DELETE FROM guests_mailbox WHERE id = :id"), mailbox)


INBOX_PATHS = ["/api/inbox/needs-you", "/api/inbox/updates", "/api/inbox/done?limit=100"]


async def test_the_items_of_the_inbox_about_rows_are_those_of_web(
    client, app_server, apps_engine, inbox_rows, stop, monkeypatch, request
):
    asked = []
    read_rows = AppServerClient.read_run_rows

    async def count_calls(self, request):
        asked.append(request["app"])
        return await read_rows(self, request)

    monkeypatch.setattr(AppServerClient, "read_run_rows", count_calls)

    seen = {}
    for username in ("op@example.com", "ana@example.com"):
        expected = (await read_in_web(app_server, apps_engine, INBOX_PATHS, username))["answers"]
        for path, (_, body) in zip(INBOX_PATHS, expected, strict=True):
            asked.clear()
            answer = await client.get(path, headers={IDENTITY_HEADER: username})
            assert answer.status_code == 200, answer.text
            found, body = (
                [
                    item
                    for item in (each["items"] if "done" in path else each)
                    if item.get("app") in APPS
                ]
                for each in (answer.json(), body)
            )
            assert found == body, (username, path)
            assert len(asked) == len(set(asked))
            seen[username, path] = {
                (item["subjectType"], item["subjectId"]): item for item in found
            }

    questions, updates, done = [seen["op@example.com", path] for path in INBOX_PATHS]
    title = request.node.name
    row = ("stop", str(stop.subject["id"]))
    question = questions[row]
    assert question["title"] == title
    assert question["subjectLabel"] == "Place to stop"
    assert [link["label"] for link in question["parents"]] == ["Routes", f"{title} route"]
    # An answer keeps the name that its row had.
    assert done[row]["title"] == "key"
    assert ("diary", inbox_rows.diary["id"]) in updates
    assert ("mailbox", inbox_rows.mailbox["id"]) not in updates
    assert ("route", inbox_rows.lost) not in updates
    own_updates = seen["ana@example.com", "/api/inbox/updates"]
    assert own_updates["mailbox", inbox_rows.mailbox["id"]]["title"] == "ana@example.com"


async def test_the_inbox_answers_when_the_app_server_does_not(
    client, inbox_rows, set_app_server, caplog
):
    set_app_server(get_free_port())

    questions, updates, _ = [await client.get(path) for path in INBOX_PATHS]

    assert questions.status_code == updates.status_code == 200
    shown = {
        (item["subjectType"], item["subjectId"]): item
        for item in updates.json()
        if item.get("app") in APPS
    }
    # Nobody can say that the row is deleted, so its failure stays.
    assert shown["route", inbox_rows.lost]["title"] == "key"
    assert ("diary", inbox_rows.diary["id"]) not in shown
    assert "The Inbox shows less of the rows of the app tours." in caplog.text


async def test_only_the_owner_of_a_row_sees_the_line_of_a_route(
    engine, client, apps_engine, account_id
):
    rows = await add_rows(apps_engine, account_id)
    answer = await client.post(f"/api/probe/reads/diaries/{rows.diary_id}/announce")
    assert answer.status_code == 200, answer.text
    [line] = await list_lines(engine, "diary.opened", {"type": "diary", "id": rows.diary_id})

    seen = []
    for username in ("op@example.com", "second@example.com"):
        headers = {IDENTITY_HEADER: username}
        feed = (await client.get("/api/events", headers=headers)).json()
        links = await client.get(f"/api/events/{line.id}/destinations", headers=headers)
        seen.append((line.id in [each["seq"] for each in feed["items"]], links.status_code))
    assert seen == [(True, 200), (False, 404)]

    path = f"/api/events/{line.id}/destinations"
    assert (await client.get(path)).json()["isSubjectAvailable"]
    with apps_engine.begin() as connection:
        connection.execute(text("DELETE FROM probe_diary WHERE id = :id"), {"id": rows.diary_id})
    assert not (await client.get(path)).json()["isSubjectAvailable"]


async def test_core_shows_what_the_file_of_a_workflow_says(engine, client, hosts):
    hosts.run_agent = answering({"text": "# Draft"}, agent="bulletin.draft")
    write, survey = get_workflow("bulletin.write"), get_workflow("survey-a-repo")

    assert write.get_label() == write._file["label"]
    assert survey.get_agent_slug() == survey._file["agent"] == "surveyor"
    assert list_answer_names("greet-new-person") == ["greeting"]

    run = await run_to_end(engine, "greet-new-person", person="Ada")
    answer = await client.get(f"/api/runs/{run.id}")
    assert answer.status_code == 200, answer.text
    assert answer.json()["texts"] == {"greeting": "Hello Ada"}


async def test_the_tools_and_the_chat_commands_are_those_of_web(web, app_server, apps_engine):
    expected = await read_in_web(app_server, apps_engine, [], "op@example.com")
    # The app server gives each schema the name of its app, which the document of web does not.
    text = json.dumps({"openapi": web.openapi(), "tools": web.state.tool_parameters})
    for owner in (*APPS, "workflows"):
        text = text.replace(f'"#/components/schemas/{owner}__', '"#/components/schemas/')
        text = text.replace(f'"#/$defs/{owner}__', '"#/$defs/').replace(f'"{owner}__', '"')
    found = json.loads(text)
    # The process of the tests has the proof app too.
    tools = {name: tool for name, tool in found["tools"].items() if "field_notes" not in name}
    # A Workflow file that another test module loaded stays in the registry, with no route here.
    commands = {name: tool for name, tool in web.state.chat_commands.items() if tool in tools}

    assert commands == expected["commands"]
    assert {"bulletin.write", "greet-new-person"} < set(expected["commands"])
    assert tools == expected["tools"]
    assert "bulletin_add_post" in tools
    # Web has one route for all pages, and no tool reads a page.
    paths = {
        path: operations
        for path, operations in expected["openapi"]["paths"].items()
        if path.startswith("/api/") and "/pages" not in path
    }
    assert {path: found["openapi"]["paths"][path] for path in paths} == paths


PINGS = "/_external/github/pings"


async def ping(client, counter, action: str, *, signature="right", **fields) -> object:
    """Send a delivery to the webhook of ``probe``. ``delivery`` is its key."""
    headers = {"X-Probe-Signature": signature}
    if key := fields.pop("delivery", ""):
        headers["X-Delivery"] = key
    return await client.post(
        f"{PINGS}/{counter.subject['id']}", json={"action": action, **fields}, headers=headers
    )


async def test_the_answers_of_a_webhook_are_those_of_its_code(client, counter, caplog):
    wrong = await ping(client, counter, "start", signature="wrong")
    blocked = await ping(client, counter, "start", signature="blocked")
    check = await client.get(f"{PINGS}/{counter.subject['id']}?challenge=a%20b")
    unhandled = await ping(client, counter, "other")
    empty = await ping(client, counter, "count")

    assert wrong.status_code == 401
    assert wrong.json()["detail"].startswith("The webhook signature is not correct.")
    assert (blocked.status_code, blocked.json()["detail"]) == (403, "This sender is blocked.")
    assert blocked.headers["x-reason"] == "blocked"
    assert (check.status_code, check.text) == (200, "a b")
    assert unhandled.json() == {"accepted": True, "handled": False}
    # FastAPI answers for a handler that returns nothing.
    assert (empty.status_code, empty.json(), counter.read()) == (200, None, 1)


async def test_a_delivery_runs_one_time_as_its_person_and_a_repeat_gets_its_answer(
    engine, client, counter, list_actions
):
    async with session_scope(engine) as session:
        person = await Account.get_or_create(session, "sender@example.com")
        await VaultSecret.connect(
            session,
            audience=Audience.mcp("sender"),
            account_id=person.id,
            refresh_token="token",
            scopes=[],
            identity={"authority": "https://github.com", "subject": "person-1"},
            identity_status=IdentityStatus.RESOLVED,
        )
    key = str(uuid7())

    first = await ping(client, counter, "start", delivery=key, person="person-1")
    again = await ping(client, counter, "start", delivery=key, person="person-1")

    assert (first.status_code, first.headers["x-probe"]) == (202, "yes"), first.text
    assert again.json() == {"count": 1}
    run = await park(engine, first.json()["run"], "password")
    assert run.account_id == person.id
    async with get_session(engine) as session:
        attributes = await session.scalar(
            text("SELECT attributes FROM dbos.workflow_status WHERE workflow_uuid = :id"),
            {"id": run.id},
        )
    assert attributes["started_by"] == "webhook"
    assert attributes["delivery"] == {"provider": "github", "key": key}
    assert list_actions() == []


async def test_a_handler_that_fails_saves_nothing_and_runs_again(client, counter, list_actions):
    key = str(uuid7())

    failed = await ping(client, counter, "fail", delivery=key)
    assert (failed.status_code, failed.json()["detail"]) == (409, "Not now.")
    assert (counter.read(), list_actions()) == (0, [])

    again = await ping(client, counter, "count", delivery=key)
    assert (again.status_code, counter.read()) == (200, 1)


async def test_a_refused_person_gets_an_acknowledgement(client, counter, monkeypatch):
    key = str(uuid7())
    denied = await ping(client, counter, "deny", delivery=key)
    repeated = await ping(client, counter, "deny", delivery=key)
    assert (denied.status_code, denied.json()) == (200, {"accepted": False, "refused": True})
    assert repeated.json() == {"count": 0}

    # Core refuses the start after the app server saved the writes, so the handler must not run
    # again.
    monkeypatch.setattr(Account, "can_use_workflow", AsyncMock(return_value=False))
    key = str(uuid7())
    refused = await ping(client, counter, "start", delivery=key)
    repeated = await ping(client, counter, "start", delivery=key)
    assert (refused.status_code, refused.json()) == (200, {"accepted": False, "refused": True})
    assert repeated.json() == {"count": 1}


async def test_a_delivery_whose_answer_got_lost_runs_its_handler_one_time(
    engine, client, counter, monkeypatch, list_actions
):
    send_webhook_request = AppServerClient.send_webhook_request

    async def lose_answer(self, request: dict) -> dict:
        answer = await send_webhook_request(self, request)
        if request["asks"] == "handler":
            raise AppServerDownError("gone")
        return answer

    monkeypatch.setattr(AppServerClient, "send_webhook_request", lose_answer)
    key = str(uuid7())
    lost = await ping(client, counter, "start", delivery=key)
    assert (lost.status_code, len(list_actions())) == (502, 1)
    monkeypatch.undo()

    again = await ping(client, counter, "start", delivery=key)

    assert (again.status_code, counter.read()) == (202, 1), again.text
    await park(engine, again.json()["run"], "password")
    assert len(await list_lines(engine, "workflow.scheduled", counter.subject)) == 1
    assert list_actions() == []


async def test_two_calls_for_one_delivery_save_the_writes_of_one(client, counter, apps_engine):
    key = str(uuid7())
    first = asyncio.create_task(ping(client, counter, "wait", delivery=key))
    await asyncio.sleep(0.5)
    # Web lost the first call, and the sender sends the delivery again while the app server works.
    await release_delivery("github", key)
    second = await ping(client, counter, "wait", delivery=key)

    for answer in (await first, second):
        assert (answer.status_code, answer.json()) == (200, {"waited": True})
    with apps_engine.connect() as connection:
        written = connection.scalar(
            text("SELECT count(*) FROM probe_counter WHERE count = :id"),
            {"id": counter.subject["id"]},
        )
    assert written == 1


async def test_a_subscriber_of_an_event_of_a_webhook_knows_the_delivery(client, counter):
    heard = []

    async def hear(sender, **facts) -> None:
        heard.append((facts, current_delivery.get()))

    key = str(uuid7())
    with signal("probe.pinged").connected_to(hear):
        await ping(client, counter, "publish", delivery=key, person="person-2")

    assert heard == [({"note": "hi"}, Delivery("github", key, "person-2"))]


async def test_core_deletes_only_the_receipts_of_old_deliveries(apps_engine):
    now = datetime.now(UTC)
    expiries = {"old": now - timedelta(minutes=1), "new": now + timedelta(days=1), "step": None}
    with Session(apps_engine) as session, session.begin():
        for run_id, expires_at in expiries.items():
            session.add(
                Receipt(run_id=run_id, position=0, name="x", result={}, expires_at=expires_at)
            )

    await actions.delete_expired_receipts()

    with Session(apps_engine) as session:
        found = select(Receipt.run_id).where(Receipt.run_id.in_(expiries))
        assert set(session.scalars(found)) == {"new", "step"}


async def publish_told(engine, counter, **facts) -> None:
    async with session_scope(engine):
        await publish("probe.told", counter_id=int(counter.subject["id"]), **facts)


async def list_jobs() -> list[WorkflowStatus]:
    """The jobs that did not end."""
    return await DBOS.list_workflows_async(
        name="app_server.event", status=["ENQUEUED", "PENDING"], load_output=False
    )


async def wait_for_jobs() -> None:
    async with asyncio.timeout(30):
        while await list_jobs():
            await asyncio.sleep(0.05)


async def list_asks(engine, counter) -> list[Run]:
    async with get_session(engine) as session:
        return await Run.list_for_subject(
            session, subject_type="counter", subject_id=counter.subject["id"], kind="probe.ask"
        )


async def test_a_subscriber_takes_an_event_after_the_commit_when_its_filter_matches(
    engine, counter, monkeypatch
):
    send = create_autospec(
        AppServerClient.send_event_request, side_effect=AppServerClient.send_event_request
    )
    monkeypatch.setattr(AppServerClient, "send_event_request", send)

    with pytest.raises(RuntimeError):
        async with session_scope(engine):
            await publish("probe.told", counter_id=int(counter.subject["id"]), loud=True, amount=5)
            raise RuntimeError("The publisher fails.")
    await publish_told(engine, counter, loud=False, amount=5)
    await publish_told(engine, counter, loud=True, amount=1)
    await wait_for_jobs()

    assert counter.read() == 1
    assert send.await_count == 1


async def test_an_event_with_a_fact_that_is_not_json_goes_to_nobody_and_the_publisher_goes_on(
    engine, counter, caplog
):
    await publish_told(engine, counter, loud=True, amount=object())

    assert await list_jobs() == []
    assert "probe cannot take the event probe.told" in caplog.text


BOOKING = {
    "event_type_id": 1,
    "starts_at": datetime(2031, 3, 1, 10, tzinfo=UTC),
    "ends_at": datetime(2031, 3, 1, 11, tzinfo=UTC),
    "organizer_email": "nobody@example.com",
    "attendee_emails": [],
}


def read_meetings(apps_engine, uid: str) -> list[tuple]:
    with apps_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id, starts_at, log FROM diary_meeting WHERE booking_uid = :uid"),
            {"uid": uid},
        )
        return [tuple(row) for row in rows]


async def list_meeting_runs(engine, meeting_id: int) -> list[Run]:
    async with get_session(engine) as session:
        return await Run.list_for_subject(
            session, subject_type="meeting", subject_id=str(meeting_id), kind="diary.prepare"
        )


async def test_the_event_of_a_webhook_saves_a_row_and_starts_runs_as_its_person(
    engine, apps_engine, monkeypatch
):
    async with session_scope(engine) as session:
        writer = await Account.get_or_create(session, "event-writer@example.com")
        writer_id = writer.id
    monkeypatch.setattr(VaultSecret, "get_owner_id", AsyncMock(return_value=writer_id))
    # Another test of the module makes runs of this workflow too.
    thanked = {run.id for run in await list_runs(engine, "thank-the-organizer")}
    token = current_delivery.set(Delivery("github", "key-1", "583"))
    try:
        async with session_scope(engine):
            booking = BOOKING | {"organizer_email": "ada@example.com"}
            await BookingCreated(booking_uid="uid-1", **booking).publish()
    finally:
        current_delivery.reset(token)
    await wait_for_jobs()

    [(meeting_id, starts_at, _)] = read_meetings(apps_engine, "uid-1")
    assert starts_at == BOOKING["starts_at"]
    [run] = await list_meeting_runs(engine, meeting_id)
    [thanks] = [
        thank for thank in await list_runs(engine, "thank-the-organizer") if thank.id not in thanked
    ]
    for each in (run, thanks):
        ended = await wait_for(engine, each.id, RunState.FINISHED, RunState.FAILED)
        assert (ended.state, ended.account_id) == (RunState.FINISHED, writer_id), ended.failure
    assert read_meetings(apps_engine, "uid-1")[0][2] == "prepared"
    [line] = await list_lines(engine, "workflow.scheduled", {"type": "meeting", "id": meeting_id})
    assert "person" not in line.payload
    with apps_engine.connect() as connection:
        # The Python subscriber got a time and not a text.
        assert connection.scalar(text("SELECT count(*) FROM probe_counter WHERE count = 2031"))


async def test_an_event_of_a_person_who_cannot_write_saves_no_row(engine, apps_engine):
    review = {
        "repo": "acme/site",
        "pr_number": 1,
        "branch": "main",
        "action": "approved",
        "reviewer": "ada",
        "author_is_bot": False,
        "is_latest_commit": True,
    }
    for uid, can_write in (("uid-stranger", False), ("uid-writer", True)):
        async with session_scope(engine):
            await publish(
                "github.pr_review_submitted", body=uid, author_can_write=can_write, **review
            )
    await wait_for_jobs()

    assert read_meetings(apps_engine, "uid-stranger") == []
    assert len(read_meetings(apps_engine, "uid-writer")) == 1


async def test_an_event_arrives_when_the_app_server_is_up_again(
    engine, counter, monkeypatch, caplog
):
    app = get_app("probe")
    down = AppServerClient(f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET)
    with monkeypatch.context() as outage:
        outage.setattr(app, "app_server", down)
        await publish_told(engine, counter, loud=True, amount=1)
        await wait_until(lambda: "probe did not take the event probe.told" in caplog.text)
    await wait_for_jobs()

    assert counter.read() == 1


@pytest.mark.parametrize("is_answered", [False, True])
async def test_a_stop_of_web_around_the_answer_gives_one_write_and_one_run(
    engine, counter, monkeypatch, list_actions, is_answered
):
    send_event = AppServerClient.send_event_request
    is_stopping = asyncio.Event()

    async def send_and_stop(self, request):
        if is_stopping.is_set():
            return await send_event(self, request)
        if is_answered:
            await send_event(self, request)
        is_stopping.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(AppServerClient, "send_event_request", send_and_stop)
    await publish_told(engine, counter, loud=True, what="start", amount=1)
    await asyncio.wait_for(is_stopping.wait(), 20)

    await restart()
    await wait_for_jobs()
    await wait_until(lambda: not list_actions())

    [run] = await list_asks(engine, counter)
    await park(engine, run.id, "password")
    # The gate of the run adds 100.
    assert counter.read() == 101


async def test_a_lost_answer_runs_the_subscriber_one_time(
    engine, counter, monkeypatch, list_actions
):
    send_event = AppServerClient.send_event_request
    requests = []

    async def lose_answer(self, request):
        requests.append(request["id"])
        answer = await send_event(self, request)
        if len(requests) == 1:
            raise AppServerDownError("The connection ended.")
        return answer

    monkeypatch.setattr(AppServerClient, "send_event_request", lose_answer)

    await publish_told(engine, counter, loud=True, what="start", amount=1)
    await wait_for_jobs()

    assert requests == [requests[0]] * 2
    [run] = await list_asks(engine, counter)
    await park(engine, run.id, "password")
    # The gate of the run adds 100.
    assert counter.read() == 101


async def test_an_app_that_fails_stops_no_other_app_and_tells_its_account_after_a_day(
    engine, apps_engine, account_id, monkeypatch
):
    monkeypatch.setattr(events, "GIVE_UP_AFTER", timedelta(0))
    with apps_engine.connect() as connection:
        count_bookings = text("SELECT count(*) FROM probe_counter WHERE count = 2031")
        before = connection.scalar(count_bookings)

    async with session_scope(engine):
        await publish("cal_com.booking_created", booking_uid="uid-fails", **BOOKING)
    await wait_for_jobs()

    assert len(read_meetings(apps_engine, "uid-fails")) == 1
    with apps_engine.connect() as connection:
        # The write of the subscriber that failed is gone.
        assert connection.scalar(count_bookings) == before
    async with get_session(engine) as session:
        notification = await session.scalar(
            select(Notification).where(
                Notification.account_id == account_id,
                Notification.reason == "app_server.event_failed",
            )
        )
    assert notification.body == (
        "Druks tried for a day and could not give the event cal_com.booking_created to probe: "
        "The app server refused the call: The event cal_com.booking_created failed: "
        "its own code raised RuntimeError"
    )


@contextmanager
def publishing_at(depth: int) -> Iterator[None]:
    """Publish as a run at this place of a chain."""
    token = current_cause.set(Cause(depth, "workflow", True))
    try:
        yield
    finally:
        current_cause.reset(token)


@pytest.mark.parametrize("what", ["start", "announce"])
@pytest.mark.parametrize("is_left", [False, True])
async def test_a_chain_of_runs_keeps_its_depth_through_a_subscriber(
    engine, counter, monkeypatch, list_actions, what, is_left
):
    if is_left:
        # The job ends before it does the actions of the subscriber.
        monkeypatch.setattr(events, "do_actions", AsyncMock())
        monkeypatch.setattr(actions, "_WAIT_FOR_CALLER", timedelta(0))
    with publishing_at(6):
        await publish_told(engine, counter, what=what)
    if is_left:
        await wait_for_jobs()
        monkeypatch.undo()
        monkeypatch.setattr(actions, "_WAIT_FOR_CALLER", timedelta(0))
        await enqueue_remaining(engine)
    await wait_until_asked(engine, counter)

    [run] = await list_asks(engine, counter)
    async with get_session(engine) as session:
        attributes = await session.scalar(
            select(workflow_status.c.attributes).where(workflow_status.c.workflow_uuid == run.id)
        )
    assert (attributes["depth"], attributes["started_by"]) == (7, "workflow")
    assert run.started_by == "workflow"


async def test_a_start_that_follows_the_event_of_a_person_names_no_person(
    engine, counter, account_id
):
    token = current_account_id.set(account_id)
    try:
        await publish_told(engine, counter, what="start")
    finally:
        current_account_id.reset(token)
    await wait_until_asked(engine, counter)

    [run] = await list_asks(engine, counter)
    assert run.account_id == account_id
    [line] = await list_lines(engine, "workflow.scheduled", counter.subject)
    assert "person" not in line.payload


async def wait_until_asked(engine, counter) -> None:
    async with asyncio.timeout(30):
        while not await list_asks(engine, counter):
            await asyncio.sleep(0.05)


async def test_a_chain_at_the_limit_starts_no_run_of_a_file(engine, apps_engine):
    with publishing_at(MAX_HOPS):
        async with session_scope(engine):
            await publish("cal_com.booking_created", booking_uid="uid-3", **BOOKING)
    await wait_for_jobs()

    [(meeting_id, *_)] = read_meetings(apps_engine, "uid-3")
    assert await list_meeting_runs(engine, meeting_id) == []
    [line] = await list_lines(engine, "workflow.not_started", {"type": "meeting", "id": meeting_id})
    assert f"a chain of {MAX_HOPS + 1} runs" in line.payload["summary"]


async def test_subscribers_that_announce_to_each_other_stop_at_the_limit(
    engine, counter, caplog, list_actions
):
    await publish_told(engine, counter, what="loop")
    await wait_until(lambda: "it ends a chain of" in caplog.text)
    await wait_for_jobs()

    assert counter.read() == MAX_HOPS


@pytest.mark.parametrize("is_queued", [False, True])
async def test_a_start_of_a_file_that_fails_gives_one_run_after_the_next_try(
    engine, apps_engine, monkeypatch, list_actions, is_queued
):
    owner, name = (Run, "create_row") if is_queued else (Workflow, "_get_run_account")
    call = getattr(owner, name).__func__
    is_away = True

    async def fail(cls, *args, **kwargs):
        # The run itself makes its row too, and must not fail.
        if is_away and current_workflow.get(None) is None:
            raise ConnectionError("The database is away.")
        return await call(cls, *args, **kwargs)

    monkeypatch.setattr(owner, name, classmethod(fail))
    monkeypatch.setattr(actions, "_WAIT_FOR_CALLER", timedelta(0))
    uid = f"uid-away-{is_queued}"
    thanks = len(await list_runs(engine, "thank-the-organizer"))

    async with session_scope(engine):
        booking = BOOKING | {"organizer_email": "ada@example.com"}
        await publish("cal_com.booking_created", booking_uid=uid, **booking)
    await wait_for_jobs()
    assert len(list_actions()) == 2
    is_away = False
    await enqueue_remaining(engine)
    await wait_until(lambda: not list_actions())

    [(meeting_id, *_)] = read_meetings(apps_engine, uid)
    [run] = await list_meeting_runs(engine, meeting_id)
    ended = await wait_for(engine, run.id, RunState.FINISHED, RunState.FAILED)
    assert ended.state == RunState.FINISHED, ended.failure
    assert len(await list_runs(engine, "thank-the-organizer")) == thanks + 1
    subject = {"type": "meeting", "id": meeting_id}
    assert len(await list_lines(engine, "workflow.scheduled", subject)) == 1


async def test_a_start_of_a_file_that_fails_for_a_day_tells_the_account(
    engine, apps_engine, account_id, monkeypatch, list_actions
):
    fail = AsyncMock(side_effect=ConnectionError("The database is away."))
    monkeypatch.setattr(Workflow, "_get_run_account", fail)
    monkeypatch.setattr(actions, "GIVE_UP_AFTER", timedelta(0))

    async with session_scope(engine):
        await publish("cal_com.booking_created", booking_uid="uid-day", **BOOKING)
    await wait_for_jobs()

    assert len(read_meetings(apps_engine, "uid-day")) == 1
    async with get_session(engine) as session:
        bodies = await session.scalars(
            select(Notification.body).where(
                Notification.account_id == account_id,
                Notification.reason == "app_server.action_failed",
            )
        )
    assert (
        "Druks tried for a day and could not start diary.prepare for the app diary: "
        "The database is away."
    ) in bodies.all()


async def test_an_event_starts_a_run_as_each_actor_and_says_who_has_no_account(
    engine, apps_engine, monkeypatch, list_actions
):
    async with session_scope(engine) as session:
        guest = await Account.get_or_create(session, "event-guest@example.com")
        guest_id = guest.id
    owners = {"guest": guest_id, "stranger": None}

    async def get_owner_id(session, *, authority, subject):
        return owners[subject]

    monkeypatch.setattr(VaultSecret, "get_owner_id", get_owner_id)
    token = current_delivery.set(Delivery("github", "key-2", None))
    try:
        async with session_scope(engine):
            booking = BOOKING | {"event_type_id": 2, "attendee_emails": list(owners)}
            await publish("cal_com.booking_created", booking_uid="uid-actors", **booking)
    finally:
        current_delivery.reset(token)
    await wait_for_jobs()

    [(meeting_id, *_)] = read_meetings(apps_engine, "uid-actors")
    async with get_session(engine) as session:
        [run] = await Run.list_for_subject(
            session, subject_type="meeting", subject_id=str(meeting_id), kind="diary.remind"
        )
    assert run.account_id == guest_id
    [line] = await list_lines(engine, "workflow.not_started", {"type": "meeting", "id": meeting_id})
    assert "No account has a sign-in to GitHub with the id stranger" in line.payload["summary"]


async def test_a_late_event_cancels_only_a_run_from_before_it(
    engine, counter, monkeypatch, list_actions
):
    is_held = asyncio.Event()
    send_event = AppServerClient.send_event_request

    async def wait_and_send(self, request):
        await is_held.wait()
        return await send_event(self, request)

    monkeypatch.setattr(AppServerClient, "send_event_request", wait_and_send)
    await publish_told(engine, counter, what="cancel")
    late_id = await start(engine, "probe.ask", counter.subject)
    await park(engine, late_id, "password")
    is_held.set()
    await wait_for_jobs()

    assert (await park(engine, late_id, "password")).state == RunState.PARKED

    await publish_told(engine, counter, what="cancel")
    await wait_for(engine, late_id, RunState.CANCELLED)


async def test_the_start_of_a_run_in_a_body_tells_the_subscriber_and_replays(
    engine, apps_engine, counter
):
    run_id = await start(
        engine, "probe.relay", counter.subject, counter_id=int(counter.subject["id"])
    )
    await park(engine, run_id, "password")
    await wait_for_jobs()

    await restart()
    await (await park(engine, run_id, "password")).resume(word="sesame")

    run = await wait_for(engine, run_id, RunState.FINISHED, RunState.FAILED)
    assert await get_output(run) == "sesame"
    with apps_engine.connect() as connection:
        starts = text("SELECT count(*) FROM probe_counter WHERE count = 777")
        assert connection.scalar(starts) == 1


is_past_events = asyncio.Event()


@DBOS.workflow(name="test.publish_in_a_body")
async def publish_in_a_body(counter_id: int) -> None:
    for amount in (1, 2):
        await publish("probe.told", counter_id=counter_id, loud=True, amount=amount)
    await DBOS.run_step_async({"name": "wait"}, wait_once)


async def wait_once() -> None:
    if not is_past_events.is_set():
        is_past_events.set()
        await asyncio.Event().wait()


async def test_an_event_that_a_body_publishes_is_sent_one_time_in_a_replay(engine, counter):
    handle = await DBOS.start_workflow_async(publish_in_a_body, int(counter.subject["id"]))
    await asyncio.wait_for(is_past_events.wait(), 20)

    await restart()
    await (await DBOS.retrieve_workflow_async(handle.workflow_id)).get_result()
    await wait_for_jobs()

    assert counter.read() == 3


async def poll_gmail(engine) -> list[Run]:
    """Fire one tick of the watcher of Gmail, and give the runs that it started."""
    kind = "gmail-new-emails"
    known = {run.id for run in await list_runs(engine, kind)}
    await tick(engine, kind)
    runs = [run for run in await list_runs(engine, kind) if run.id not in known]
    return [await wait_for(engine, run.id, RunState.FINISHED, RunState.FAILED) for run in runs]


@pytest.fixture
async def mailbox(monkeypatch, engine):
    """What each poll of Gmail gives, and a second person who allows no app."""
    client = import_module("druks.services.gmail.client").GmailClient
    mail = {
        "message_id": "mail-1",
        "thread_id": "thread-1",
        "sender": "bo@example.com",
        "subject": "Tides",
        "snippet": "Hi",
    }
    poll = AsyncMock(return_value=("position-1", [mail]))
    monkeypatch.setattr(client, "list_new_messages", poll)
    async with session_scope(engine) as session:
        bo = await Account.get_or_create(session, "bo@example.com")
        sign_in = await VaultSecret.connect(
            session,
            Audience.service("gmail"),
            account_id=bo.id,
            refresh_token="refresh",
            scopes=get_gmail_scopes("gmail.read"),
            identity={"email": "bo@example.com"},
        )
    yield SimpleNamespace(mail=mail, poll=poll)
    async with session_scope(engine) as session:
        await (await session.get(VaultSecret, sign_in.id)).revoke("user")


async def list_sign_in_runs(engine, kind: str, sign_in: str) -> list[str]:
    async with get_session(engine) as session:
        runs = await Run.list_for_subject(
            session, subject_type=Connection.subject_type, subject_id=sign_in, kind=kind
        )
    return [run.id for run in runs]


def read_mails(apps_engine, message_id: str) -> list[tuple]:
    with apps_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT subject, host, log FROM inbox_mail WHERE message_id = :id"),
            {"id": message_id},
        )
        return [tuple(row) for row in rows]


def count_mails(apps_engine) -> int:
    """The calls of the Python subscriber of the mails."""
    with apps_engine.connect() as connection:
        return connection.scalar(text("SELECT count(*) FROM probe_counter WHERE count = 555"))


async def test_a_watcher_polls_only_a_sign_in_that_lists_an_app_of_the_app_server(
    engine, apps_engine, ana, mailbox, list_actions
):
    async with get_session(engine) as session:
        ana_id = (await session.get(VaultSecret, ana.sign_in)).account_id
    assert await poll_gmail(engine) == []

    # An app that does not take the event gets the watcher no work.
    await ana.allow("errands")
    assert await poll_gmail(engine) == []
    mailbox.poll.assert_not_awaited()
    counted = count_mails(apps_engine)

    await ana.allow("inbox")
    [polled] = await poll_gmail(engine)
    await wait_for_jobs()
    await wait_until(lambda: not list_actions())
    assert (polled.state, polled.account_id) == (RunState.FINISHED, ana_id), polled.failure
    assert await list_sign_in_runs(engine, "gmail-new-emails", ana.sign_in) == [polled.id]
    [run] = await list_runs(engine, "inbox.greet")
    run = await wait_for(engine, run.id, RunState.FINISHED, RunState.FAILED)
    assert (run.state, run.account_id) == (RunState.FINISHED, ana_id), run.failure
    assert run.started_by == "watcher"
    assert read_mails(apps_engine, "mail-1") == [("Tides", ana_id, "greeted")]
    # The sign-in does not list the Workflow file.
    assert await list_sign_in_runs(engine, "sort-app-server-mail", f"{ana.sign_in}/mail-1") == []
    assert count_mails(apps_engine) == counted + 1


async def test_a_workflow_of_the_app_server_runs_on_a_sign_in(engine, apps_engine, ana, mailbox):
    mailbox.mail["message_id"] = "mail-2"

    await ana.allow("sort-app-server-mail")
    [polled] = await poll_gmail(engine)
    await wait_for_jobs()

    assert polled.state == RunState.FINISHED, polled.failure
    [run] = await list_runs(engine, "sort-app-server-mail")
    run = await wait_for(engine, run.id, RunState.FINISHED, RunState.FAILED)
    assert run.state == RunState.FINISHED, run.failure
    assert run.account_id == polled.account_id
    item = f"{ana.sign_in}/mail-2"
    assert await list_sign_in_runs(engine, "sort-app-server-mail", item) == [run.id]
    assert run.subject_key == "Tides"
    assert await get_output(run) == {"note": "From bo@example.com"}
    # The app is not on the sign-in, so it saves no mail.
    assert read_mails(apps_engine, "mail-2") == []


async def test_a_sign_in_that_its_person_takes_back_after_the_event_saves_nothing(
    engine, apps_engine, ana, mailbox, monkeypatch
):
    mailbox.mail["message_id"] = "mail-3"
    await ana.allow("inbox", "sort-app-server-mail")
    is_held = asyncio.Event()
    monkeypatch.setattr(events, "_send_to_owner", hold_until(is_held, events._send_to_owner))
    before = len(await list_runs(engine, "sort-app-server-mail"))

    await poll_gmail(engine)
    await ana.allow()
    is_held.set()
    await wait_for_jobs()

    assert read_mails(apps_engine, "mail-3") == []
    assert len(await list_runs(engine, "sort-app-server-mail")) == before


def hold_until(event: asyncio.Event, answer):
    async def hold(*args):
        await event.wait()
        return await answer(*args)

    return hold


async def test_the_map_shows_the_python_subscriber_of_an_app_of_the_app_server(engine):
    watcher = spec.Watcher.model_validate(yaml.safe_load(WATCH))

    targets = list_event_targets({watcher.name: watcher})

    # The file of the app inbox names its own event, so this list has only the Python code.
    assert targets == {"gmail.email_received": [{"kind": "App", "name": "probe", "label": None}]}


class ShopError(Exception): ...


class Shop:
    """The client of a service, in web."""

    token = "secret"

    def __init__(self) -> None:
        self.page = {"then": "read", "cursor": "c1", "orders": [4401, 4402]}
        self.calls = []

    async def read_page(self, position, *, shop: str, at: list[int]) -> dict:
        self.calls.append((position, shop))
        self.pid = at[1]
        return self.page | {"at": at[0]}

    async def get_order(self, id: int) -> dict:
        self.calls.append(id)
        if not id:
            raise ShopError("No order has this number.")
        # JSON makes a list of a tuple.
        return {"number": id, "lines": (1, 2)}

    async def get_item(self, id: int) -> dict:
        return await self.get_order(id)

    async def get_time(self, _id: int) -> datetime:
        return datetime.now(UTC)

    async def refuse(self, _id: int) -> None:
        raise ShopError("The shop is closed.")

    async def _delete(self, _id: int) -> None:
        self.calls.append("deleted")

    def count(self, _id: int) -> int:
        self.calls.append("counted")
        return 1

    async def request(self, _id: int, **values) -> None:
        self.calls.append("sent")

    async def api_call(self, _id: int) -> None:
        self.calls.append("sent")


# Druks defines each method that a test calls but one, which comes from a library.
for method in (
    Shop.read_page,
    Shop.get_order,
    Shop.get_item,
    Shop.get_time,
    Shop.refuse,
    Shop.request,
):
    method.__module__ = "druks.services.shop.client"


@pytest.fixture
async def shop(engine, postiz, monkeypatch):
    shop = Shop()
    monkeypatch.setattr(
        service_registry.get("postiz"), "get_client", AsyncMock(side_effect=lambda: shop)
    )
    return shop


async def poll_orders(engine) -> Run:
    known = {run.id for run in await list_runs(engine, "read-orders")}
    await tick(engine, "read-orders")
    [run] = [run for run in await list_runs(engine, "read-orders") if run.id not in known]
    run = await wait_for(engine, run.id, RunState.FINISHED, RunState.FAILED)
    await wait_for_jobs()
    return run


async def read_position(engine) -> object:
    async with get_session(engine) as session:
        return await session.scalar(
            select(WatcherPosition.position).where(WatcherPosition.name == "read-orders")
        )


def count_orders(apps_engine, number: int) -> int:
    with apps_engine.connect() as connection:
        query = text("SELECT count(*) FROM probe_counter WHERE count = :number")
        return connection.scalar(query, {"number": number})


@pytest.mark.parametrize("has_app_server", [True, False])
async def test_the_code_of_a_watcher_polls_in_the_app_server_as_in_web(
    engine, apps_engine, shop, monkeypatch, has_app_server
):
    if not has_app_server:
        monkeypatch.setattr(watchers, "_app_server", None)
    before = [count_orders(apps_engine, number) for number in (4401, 4402)]
    position = await read_position(engine)

    first = await poll_orders(engine)
    assert (first.state, await read_position(engine)) == (RunState.FINISHED, "c1"), first.failure
    assert (shop.pid == os.getpid()) == (not has_app_server)
    # The app server runs the code once more for each call, and web makes each call one time.
    assert shop.calls == [(position, "north"), 4401, 4402]
    assert [count_orders(apps_engine, number) for number in (4401, 4402)] == [
        count + 1 for count in before
    ]

    shop.calls.clear()
    shop.page = {"then": "catch", "cursor": "c2"}
    caught = await poll_orders(engine)
    assert (caught.state, await read_position(engine)) == (RunState.FINISHED, "c2"), caught.failure
    assert shop.calls == [("c1", "north"), 0]
    assert count_orders(apps_engine, len("No order has this number."))


@pytest.mark.parametrize(
    ("then", "failure", "tries"),
    [
        ("change", "where it called get_", 1),
        ("stop early", "ended where it called get_order before", 1),
        ("give a time", "called get_order with a value that is not JSON", 1),
        ("get_time", "called get_time, and its answer cannot go to the app server as JSON", 1),
        ("_delete", "called _delete, which is no async method of its client", 1),
        ("token", "called token, which is no async method of its client", 1),
        ("count", "called count, which is no async method of its client", 1),
        ("redirect", "called request with follow_redirects", 1),
        ("api_call", "called api_call, which its client has from a library", 1),
        ("exit", "raised SystemExit", 1),
        ("wait", "ran longer than 3 seconds", 1),
        ("fail", "No order in north.", 3),
        ("refuse", "The shop is closed.", 3),
    ],
)
async def test_a_poll_that_the_app_server_cannot_end_fails_and_keeps_the_position(
    engine, shop, monkeypatch, then, failure, tries
):
    monkeypatch.setattr(manifest_constants, "TIME_LIMIT", 3)
    position = await read_position(engine)
    shop.page = {"then": then, "cursor": "lost"}

    run = await poll_orders(engine)

    assert (run.state, failure in run.failure) == (RunState.FAILED, True), run.failure
    assert await read_position(engine) == position
    assert shop.calls.count((position, "north")) == tries
    assert not {"deleted", "counted", "sent"} & set(shop.calls)


async def test_a_poll_fails_while_the_app_server_is_away_and_the_next_one_goes_on(
    engine, shop, monkeypatch
):
    down = AppServerClient(f"http://127.0.0.1:{get_free_port()}", release="r1", secret=SECRET)
    with monkeypatch.context() as outage:
        outage.setattr(watchers, "_app_server", down)
        failed = await poll_orders(engine)
    assert failed.state == RunState.FAILED
    assert "The watcher 'read-orders' did not run: the app server does not answer" in failed.failure

    assert (await poll_orders(engine)).state == RunState.FINISHED
