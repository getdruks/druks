import asyncio
import contextlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from operator import attrgetter
from types import SimpleNamespace
from typing import Any, Never, NoReturn, Protocol, TypeVar
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import psycopg
import pytest
from conftest import InTestModule, capture_spans, confirmed_start, make_agent_result, reset_tracing
from dbos import DBOS, DBOSClient
from dbos import error as dbos_error
from dbos._dbos import _get_or_create_dbos_registry
from dbos._error import DBOSQueueDeduplicatedError
from dbos._serialization import DefaultSerializer
from druks import exceptions, registry, workflows
from druks.accounts.context import (
    Delivery,
    current_account_id,
    current_conversation_id,
    current_delivery,
    current_key_scope,
)
from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.enums import Role
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.models import Agent
from druks.agents.routes import router as agents_router
from druks.api.dependencies import request_session
from druks.api.server import _permission_denied_handler, _validation_error_handler
from druks.apps import App
from druks.browser.enums import BrowserSessionStatus
from druks.browser.exceptions import BrowserSessionSignedOutError
from druks.browser.models import BrowserProfile
from druks.catalog import Catalog
from druks.chat.constants import (
    CANCELLED_MESSAGE,
    CONVERSATION_HEADER,
    CREDIT_WAIT_MESSAGE,
    POST_CANCEL_WORKFLOW,
    SKIPPED_MESSAGE,
)
from druks.chat.dependencies import current_conversation
from druks.chat.models import Conversation, Message, Reminder
from druks.core.tasks import recheck_credit, record_step_changes
from druks.database import configure_session, get_session, session_scope
from druks.db import atomic, db_session
from druks.durable import (
    FatalError,
    Run,
    RunState,
    WorkflowError,
    constants,
    engine,
    get_run_phase,
)
from druks.durable.constants import (
    REPLACED_FAILURE,
    STEP_CHANGED_FAILURE,
    STEP_CHANGED_WORKFLOW,
)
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
from druks.durable.enums import AgentCallStatus, FailureKind, WorkflowEvent
from druks.durable.exceptions import ResultNotJson
from druks.durable.models import AgentCall, Artifact
from druks.events.models import Event
from druks.exceptions import PermissionDenied, SessionNotBoundError
from druks.harnesses.credit import CreditAnswer, ModelCredit
from druks.harnesses.exceptions import HarnessCreditError, HarnessTimeoutError
from druks.harnesses.registry import get_harnesses
from druks.mcp.constants import RIG_SERVER_NAME
from druks.mcp.server import create_mcp_app
from druks.models import StoredSubject
from druks.notifications.models import Notification
from druks.registry import EventRegistry, Registry
from druks.sandbox import Sandbox
from druks.sandbox.datastructures import AgentResult
from druks.schedules.exceptions import ScheduleSkipped
from druks.schedules.models import Schedule
from druks.schedules.routes import router as schedules_router
from druks.schedules.service import apply_schedule, run_schedule
from druks.schemas import InstructionOutput
from druks.secrets.datastructures import Audience
from druks.secrets.enums import IdentityStatus, SecretKind
from druks.secrets.models import VaultSecret
from druks.services import OauthClient
from druks.services.exceptions import SignedOutError
from druks.services.github import Github
from druks.settings import Settings, Urls, configure_settings, get_settings
from druks.signals import publish, subscribe
from druks.teams.models import Team
from druks.testing import asgi_client, init_db, run_workflow, worker_name
from druks.user_settings.models import InstallationSettings, SettingsOverride
from druks.user_settings.routes import router as settings_router
from druks.webhooks import WebhookEvent
from druks.workflows import (
    GATE_TTL_SECONDS,
    Gate,
    Instruction,
    OperatorReply,
    Subject,
    Workflow,
    step,
    task,
)
from druks.workspaces import Workspace
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize
from fastapi import Depends, FastAPI
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import StatusCode
from pydantic import ValidationError, create_model
from sqlalchemy import NullPool, column, create_engine, delete, func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"

# Each test names its agent. Druks refuses a second agent with the same name.
AGENT = {
    "description": "Does the work it is given.",
    "instructions": "Do the work you are given.",
    "skills": [],
    "services": [],
    "harness": "claude",
    "model": "anthropic/claude-opus-4-7",
    "is_private": False,
}
# What a harness reports for a call, and what the span of the call carries for it.
USAGE = {
    "provider": "anthropic",
    "input_tokens": 100,
    "output_tokens": 20,
    "cache_read_input_tokens": 5,
    "cache_creation_input_tokens": 3,
}
USAGE_ATTRIBUTES = {
    "druks.usage.input_tokens": 108,
    "druks.usage.output_tokens": 20,
    "druks.usage.cached_input_tokens": 5,
    "druks.usage.cache_creation_tokens": 3,
    "druks.usage.reasoning_tokens": 0,
    "druks.usage.total_tokens": 128,
    "druks.cost_usd": 0.42,
}


try:
    psycopg.connect(f"{PG_BASE}/postgres", connect_timeout=2).close()
except psycopg.Error:
    POSTGRES_AVAILABLE = False
else:
    POSTGRES_AVAILABLE = True


pytestmark = [
    pytest.mark.skipif(not POSTGRES_AVAILABLE, reason="test Postgres not reachable"),
    pytest.mark.asyncio(loop_scope="module"),
]


class Decision(InstructionOutput):
    # DBOS must be able to pickle this step result.
    action: str


class ReviewResult(InstructionOutput):
    action: str

    def to_artifact(self) -> dict[str, str]:
        return {"kind": "markdown", "title": "Review", "content": self.action}

    def to_event(self) -> dict[str, str]:
        return {"topic": "review.completed", "summary": self.action}


class DurableSdk(InTestModule, App):
    name = "durable_sdk"
    package = __name__
    decider = Instruction(contract=Decision, prompt="t")


SINK: list[str] = []
TASK_RETRY_ATTEMPTS = 0
STEP_RETRY_ATTEMPTS = 0


class Widget(StoredSubject):
    __tablename__ = "test_widgets"

    def __str__(self) -> str:
        return f"W-{self.id}"


class Gadget(Subject):
    pass


class RigWorkspace(Workspace):
    @classmethod
    async def get_rig(cls, subject):
        return Sandbox(setup="setup.sh", script="apt-get install -y redis")


@pytest.fixture(autouse=True)
def sandbox_lease(monkeypatch):
    monkeypatch.setattr(
        "druks.sandbox.client.Client.lease", lambda self, **kwargs: contextlib.nullcontext()
    )


@pytest.fixture(scope="module", autouse=True)
async def runtime():
    original_settings = get_settings()

    admin = psycopg.connect(f"{PG_BASE}/postgres", autocommit=True)
    admin.execute(f"DROP DATABASE IF EXISTS {DB}")
    admin.execute(f"CREATE DATABASE {DB}")
    admin.close()

    schema_engine = create_engine(URL)
    init_db(schema_engine)
    engine = create_async_engine(URL, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)

    async with get_session(engine) as session:
        account = Account(username="op@example.com", is_default=True)
        session.add(account)
        await session.flush()
        session.add_all(
            Widget(id=subject_id)
            for subject_id in (7, 4242, 636363, 424242, 515151, 878787, 909090, 313131, 616161)
        )
        session.add(
            VaultSecret(
                kind=SecretKind.SUBSCRIPTION,
                audience=Audience.provider("anthropic"),
                account_id=account.id,
                identity={"email": account.username},
                secrets={"claudeAiOauth": {"accessToken": "t"}},
            )
        )
        await session.commit()

    @task
    async def record_task(repo: str) -> None:
        SINK.append(f"task:{repo}")

    @task(retries=1)
    async def retry_task() -> None:
        global TASK_RETRY_ATTEMPTS
        TASK_RETRY_ATTEMPTS += 1
        if TASK_RETRY_ATTEMPTS == 1:
            raise RuntimeError("retry task")
        SINK.append("task:retried")

    @task(every="0 0 1 1 *")
    async def scheduled_task() -> None:
        SINK.append("task:scheduled")

    class Approve(Gate):
        name = "approve"
        action: str = ""

        @classmethod
        async def on_wait(cls, workflow: Workflow) -> None:
            SINK.append("approve:notified")

    class Confirm(Gate):
        name = "confirm"
        action: str = ""

    class SampleFlow(Workflow):
        subject = Widget

        @step
        async def note_repo(self, repo: str) -> str:
            return f"recorded:{repo}"

        async def run_multistep(self, repo: str) -> None:
            await self.note_repo(repo)
            decision = await Approve.wait()
            if decision.action == "close":
                raise FatalError("closed at review")

    class AgentFlow(Workflow):
        DECIDER = DurableSdk.decider

        async def run(self, repo: str) -> None:
            decision = await self.DECIDER(body="x")

            SINK.append(f"instep-journal:{len(self.journal.filter(Decision))}")
            if decision.action == "stop":
                raise FatalError("stopped by agent")

    class AgentBodyFlow(Workflow):
        async def run_multistep(self, repo: str) -> None:
            decision = await AgentFlow.DECIDER(body="x")
            assert self.journal.latest(Decision) is decision
            SINK.append(f"body-journal:{len(self.journal.filter(Decision))}:{decision.action}")

    class RigFlow(Workflow):
        workspace_class = RigWorkspace

        async def run_multistep(self, ending: str) -> None:
            await DurableSdk.decider(body="x")
            if ending == RunState.FAILED:
                raise FatalError("failed with its rig")

    class RecordFeedback(Workflow):
        @step
        async def note_repo(self, repo: str) -> None:
            SINK.append(repo)

        async def run_multistep(self, repo: str) -> None:
            await self.note_repo(repo)

    class RetryingStepFlow(Workflow):
        @step(retries=1)
        async def unreliable(self) -> None:
            global STEP_RETRY_ATTEMPTS
            STEP_RETRY_ATTEMPTS += 1
            if STEP_RETRY_ATTEMPTS == 1:
                raise RuntimeError("retry step")
            SINK.append("step:retried")

        async def run_multistep(self) -> None:
            await self.unreliable()

    class ChildFlow(Workflow):
        async def run(self) -> None:
            SINK.append("child:ran")

    class ParentFlow(Workflow):
        async def run_multistep(self) -> None:
            await ChildFlow.start(subject=None)

    class EnqueueInStepFlow(Workflow):
        @step
        async def misuse(self) -> None:
            await record_task.enqueue(repo="from-a-step")

        async def run_multistep(self) -> None:
            await self.misuse()

    class EnqueueInBodyFlow(Workflow):
        async def run_multistep(self) -> None:
            await record_task.enqueue(repo="from-a-body")

    class DailySweep(Workflow):
        every = "0 0 1 1 *"

        async def run(self) -> str:
            SINK.append("swept")
            SINK.append(f"sweep-unattended:{self._is_unattended}")
            return "Two rows swept"

    class ScheduledDispatch(Workflow):
        subject = Widget
        every = "0 */4 * * *"

        @classmethod
        async def dispatch(cls) -> str:
            return await cls.start(subject=await Widget.get(id=313131))

        async def run(self) -> None: ...

    class PolicyFlow(Workflow):
        subject = Widget

        @classmethod
        async def dispatch(cls) -> str:
            return await cls.start(subject=await Widget.get(id=616161))

        async def run(self) -> None: ...

    class DispatchingFlow(Workflow):
        async def run_multistep(self) -> None:
            SINK.append(f"dispatched:{await PolicyFlow.dispatch()}")

    class ReplacingFlow(Workflow):
        async def run_multistep(self) -> None:
            SINK.append(f"replaced:{await DoubleGateFlow.replace(subject=Widget(id=818181))}")

    class SubjectFlow(Workflow):
        subject = Widget

        async def run(self) -> Decision:
            SINK.append(f"subj-id:{(await self.subject).id}")
            return Decision(action="ok")

    class DoubleGateFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            first = await Approve.wait()
            SINK.append(f"round1:{first.action}")
            second = await Approve.wait()
            SINK.append(f"round2:{second.action}")
            replies = [reply.action for reply in self.journal.filter(Approve)]
            SINK.append(f"gate-journal:{replies}")
            SINK.append("gate:completed")
            if SINK.count("gate:completed") == 1:
                raise asyncio.CancelledError

    class ConfirmFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            reply = await Confirm.wait()
            SINK.append(f"confirmed:{reply.action}")

    class SubjectlessConfirmFlow(Workflow):
        async def run_multistep(self) -> None:
            await Confirm.wait()

    class ReviewFlow(Workflow):
        async def run_multistep(self) -> None:
            await self.review()

    class AttributedFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            SINK.append(f"acct-before:{self.account_id}")
            await Approve.wait()
            SINK.append(f"acct-after:{self.account_id}")

    class TimedFlow(Workflow):
        subject = Widget

        @step
        async def work(self, seconds: float) -> None:
            await asyncio.sleep(seconds)

        async def run_multistep(self) -> None:
            await self.work(0.3)
            await Approve.wait()
            await self.work(0.2)
            SINK.append(f"duration:{(await self.get_duration()).total_seconds()}")

    class AnnounceFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await self.announce("test.revision", revision=1)
            await self.announce("test.revision", revision=2)
            marker = f"announced:{self.workflow_id}"
            SINK.append(marker)
            if SINK.count(marker) == 1:
                raise asyncio.CancelledError("Simulated worker interruption")

    configure_settings(Settings(database_url=URL))  # pyright: ignore[reportCallIssue]
    # This comes before DBOS starts. DBOS records spans for its workflows only when tracing is on.
    read_spans = capture_spans(get_settings())
    # The client can come from an earlier module, on the database of that module.
    get_dbos_client.cache_clear()
    init_dbos()
    # A run starts as an account that can use the workflow's app. The catalog must thus
    # hold the app. It is not installed. It has no package for the loader.
    installed = registry.iter_apps()
    apps = pytest.MonkeyPatch()
    apps.setattr(registry, "iter_apps", lambda: [*installed, DurableSdk])
    await launch()
    try:
        yield SimpleNamespace(
            engine=engine,
            schema_engine=schema_engine,
            SampleFlow=SampleFlow,
            AgentFlow=AgentFlow,
            AgentBodyFlow=AgentBodyFlow,
            RigFlow=RigFlow,
            RecordFeedback=RecordFeedback,
            SubjectFlow=SubjectFlow,
            ReplacingFlow=ReplacingFlow,
            DoubleGateFlow=DoubleGateFlow,
            ConfirmFlow=ConfirmFlow,
            SubjectlessConfirmFlow=SubjectlessConfirmFlow,
            ReviewFlow=ReviewFlow,
            AttributedFlow=AttributedFlow,
            AnnounceFlow=AnnounceFlow,
            TimedFlow=TimedFlow,
            ScheduledDispatch=ScheduledDispatch,
            RetryingStepFlow=RetryingStepFlow,
            EnqueueInStepFlow=EnqueueInStepFlow,
            EnqueueInBodyFlow=EnqueueInBodyFlow,
            ParentFlow=ParentFlow,
            PolicyFlow=PolicyFlow,
            DispatchingFlow=DispatchingFlow,
            record_task=record_task,
            retry_task=retry_task,
            scheduled_task=scheduled_task,
            read_spans=read_spans,
        )
    finally:
        shutdown()
        reset_tracing()
        await engine.dispose()
        schema_engine.dispose()

        apps.undo()
        DurableSdk.workflows.clear()
        configure_settings(original_settings)


@pytest.fixture
def declared_workflows():
    # A test that defines a workflow inside this fixture leaves the app's workflows as it found
    # them.
    saved = dict(DurableSdk.workflows._items)
    yield
    DurableSdk.workflows._items.clear()
    DurableSdk.workflows._items.update(saved)


async def _get_run(engine, workflow_id: str) -> Run | None:
    async with get_session(engine) as session:
        return await session.get(Run, workflow_id)


async def _wait_for_run(engine, workflow_id, predicate):
    deadline = asyncio.get_event_loop().time() + 15
    while asyncio.get_event_loop().time() < deadline:
        row = await _get_run(engine, workflow_id)
        if row and predicate(row):
            return row
        await asyncio.sleep(0.1)
    raise AssertionError(
        f"The wait timed out. The last row was {await _get_run(engine, workflow_id)}."
    )


async def _wait_for_phase(workflow_id: str, phase: str) -> None:
    async with asyncio.timeout(15):
        while await get_run_phase(workflow_id) != phase:
            await asyncio.sleep(0.1)


async def _wait_for_notifications(engine, run_id: str) -> list[Notification]:
    async with asyncio.timeout(15):
        while True:
            async with get_session(engine) as session:
                rows = await session.scalars(
                    select(Notification).where(Notification.run_id == run_id)
                )
                if notifications := list(rows):
                    return notifications
            await asyncio.sleep(0.1)


async def _get_or_create_account_id(engine, email: str) -> str:
    async with session_scope(engine) as session:
        return (await Account.get_or_create(session, email)).id


async def test_launch_commits_installation_settings_before_serving(runtime):
    async with get_session(runtime.engine) as session:
        assert await session.get(InstallationSettings, 1)


async def test_attribution_rides_the_run_and_survives_resume(runtime):
    SINK.clear()
    account_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
    workflow_id = await runtime.AttributedFlow.start(
        subject=Widget(id=878787), account_id=account_id
    )
    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    assert parked.account_id == account_id
    assert f"acct-before:{account_id}" in SINK

    await parked.resume(action="go")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert f"acct-after:{account_id}" in SINK


async def test_browser_origin_start_inherits_the_ambient_account(runtime):
    account_id = await _get_or_create_account_id(runtime.engine, "ambient@example.com")
    token = current_account_id.set(account_id)
    try:
        workflow_id = await runtime.RecordFeedback.start(subject=None, repo="owner/ambient")
    finally:
        current_account_id.reset(token)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert (await _get_run(runtime.engine, workflow_id)).account_id == account_id


async def test_duplicate_start_shares_the_run_across_accounts(runtime):
    scheduled = []

    @subscribe(WorkflowEvent.SCHEDULED, workflow=runtime.SampleFlow)
    async def saw(*, subject: Widget, **_: object) -> None:
        scheduled.append(subject)

    first = await _get_or_create_account_id(runtime.engine, "op@example.com")
    second = await _get_or_create_account_id(runtime.engine, "peer@example.com")
    subject = Widget(id=909090)
    workflow_id = await runtime.SampleFlow.start(
        subject=subject, account_id=first, repo="owner/app"
    )
    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    assert [widget.id for widget in scheduled].count(909090) == 1

    duplicate_id = await runtime.SampleFlow.start(
        subject=subject, account_id=second, repo="owner/app"
    )
    assert duplicate_id == workflow_id
    assert [widget.id for widget in scheduled].count(909090) == 1

    await parked.resume(action="merge")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)


async def test_a_start_in_a_transaction_that_rolls_back_queues_nothing(runtime):
    with pytest.raises(RuntimeError):
        async with session_scope(runtime.engine):
            workflow_id = await runtime.SampleFlow.start(
                subject=Widget(id=454545), repo="owner/app"
            )
            raise RuntimeError
    with runtime.schema_engine.connect() as connection:
        queued = connection.execute(
            select(workflow_status.c.workflow_uuid).where(
                workflow_status.c.workflow_uuid == workflow_id
            )
        ).first()
    assert not queued


async def test_a_run_parks_at_a_gate_until_a_resume_finishes_it(runtime):
    workflow_id = await runtime.SampleFlow.start(subject=Widget(id=111111), repo="owner/app")

    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    assert parked.input_gate == "approve"
    assert parked.input_expires_at == parked.input_requested_at + timedelta(
        seconds=GATE_TTL_SECONDS
    )

    await parked.resume(action="merge")
    done = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED
    )
    assert not done.input_gate
    assert not done.failure


async def test_a_run_reads_how_long_its_steps_took_not_its_wait_at_a_gate(runtime):
    workflow_id = await runtime.TimedFlow.start(subject=Widget(id=727272))

    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    await parked.resume(action="go")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    [duration] = [float(line.partition(":")[2]) for line in SINK if line.startswith("duration:")]
    # How long the two steps took depends on the machine. DBOS recorded their times.
    recorded = [
        row["completed_at_epoch_ms"] - row["started_at_epoch_ms"]
        for row in await DBOS.list_workflow_steps_async(workflow_id)
        if row["function_name"] == f"{runtime.TimedFlow.kind}.work"
    ]
    assert duration == sum(recorded) / 1000


async def test_wait_takes_only_the_facts_of_its_topic(runtime, declared_workflows):
    class WaitFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            facts = await self.wait("checks.finished", label="Waiting for checks", ttl_seconds=9)
            SINK.append(f"waited:{facts['conclusion']}")

    subject = Widget(id=770770)
    workflow_id = await WaitFlow.start(subject=subject)
    await _wait_for_phase(workflow_id, "Waiting for checks")
    waiting = await _get_run(runtime.engine, workflow_id)
    assert (waiting.state, waiting.phase) == (RunState.RUNNING, "Waiting for checks")
    async with session_scope(runtime.engine):
        await WaitFlow.answer(subject, "review.completed", decision="approve")
        await WaitFlow.answer(subject, "checks.finished", conclusion="success")

    done = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED
    )
    assert not done.input_gate
    assert SINK[-1] == "waited:success"
    with runtime.schema_engine.connect() as connection:
        topics = connection.execute(
            text("SELECT topic FROM dbos.notifications WHERE destination_uuid = :id"),
            {"id": workflow_id},
        ).scalars()
        assert list(topics) == ["checks.finished"]


async def test_sleep_releases_the_sandbox_and_ends_on_an_answer(
    runtime, monkeypatch, declared_workflows
):
    reaped: list[str] = []
    answered: list[bool] = []

    async def reap(self, *, is_ending: bool = False) -> None:
        reaped.append(self.workflow_id)

    monkeypatch.setattr(Workflow, "_reap_run", reap)

    class SleepFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            answered.append(
                await self.sleep(600, label="Waiting for checks", until="checks.finished")
            )

    subject = Widget(id=770772)
    workflow_id = await SleepFlow.start(subject=subject)
    await _wait_for_phase(workflow_id, "Waiting for checks")
    assert reaped == [workflow_id]
    async with session_scope(runtime.engine):
        await SleepFlow.answer(subject, "checks.finished")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert answered == [True]


async def test_sleep_takes_an_answer_sent_while_it_releases_the_sandbox(
    runtime, monkeypatch, declared_workflows
):
    releasing: list[str] = []
    answered: list[bool] = []

    async def slow_reap(self, *, is_ending: bool = False) -> None:
        releasing.append(self.workflow_id)
        while not answered:
            await asyncio.sleep(0.05)

    monkeypatch.setattr(Workflow, "_reap_run", slow_reap)

    class RaceFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await self.sleep(600, label="Waiting for checks", until="checks.finished")

    subject = Widget(id=770773)
    workflow_id = await RaceFlow.start(subject=subject)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: releasing)
    async with session_scope(runtime.engine):
        await RaceFlow.answer(subject, "checks.finished")
    answered.append(True)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)


async def test_sleep_without_a_topic_ends_after_its_seconds(
    runtime, monkeypatch, declared_workflows
):
    answered: list[bool] = []

    async def reap(self, *, is_ending: bool = False) -> None: ...

    monkeypatch.setattr(Workflow, "_reap_run", reap)

    class PauseFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            answered.append(await self.sleep(0.5, label="Pausing"))

    workflow_id = await PauseFlow.start(subject=Widget(id=770774))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert answered == [False]


async def test_wait_fails_with_the_failure_it_is_answered(runtime, declared_workflows):
    class FailingWaitFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await self.wait("checks.finished", label="Waiting for checks", ttl_seconds=9)

    subject = Widget(id=770771)
    workflow_id = await FailingWaitFlow.start(subject=subject)
    await _wait_for_phase(workflow_id, "Waiting for checks")
    async with session_scope(runtime.engine):
        await FailingWaitFlow.answer(subject, "checks.finished", failure="checks are red")

    done = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert done.failure == "wait on 'checks.finished' failed: checks are red"
    assert done.failure_code == "wait_failed"


async def test_a_quota_wake_reaches_only_the_runs_waiting_out_a_quota(runtime, declared_workflows):
    class QuotaWaitFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await self.wait("agents.quota", label="waiting_for_quota", ttl_seconds=60)

    class ChecksWaitFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await self.wait("checks.finished", label="Waiting for checks", ttl_seconds=60)

    quota_id = await QuotaWaitFlow.start(subject=Widget(id=770772))
    checks_id = await ChecksWaitFlow.start(subject=Widget(id=770773))
    try:
        await _wait_for_phase(quota_id, "waiting_for_quota")
        await _wait_for_phase(checks_id, "Waiting for checks")
        async with session_scope(runtime.engine) as session:
            await Instruction.wake_runs_waiting_for_provider(session)

        await _wait_for_run(runtime.engine, quota_id, lambda run: run.state == RunState.FINISHED)
        assert (await _get_run(runtime.engine, checks_id)).state == RunState.RUNNING
    finally:
        await DBOS.cancel_workflow_async(checks_id)


async def test_duplicate_replies_to_one_round_collapse(runtime):
    workflow_id = await runtime.DoubleGateFlow.start(subject=Widget(id=515151))
    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    first_asked_at = parked.input_requested_at

    assert await parked.resume(action="first")
    assert not await parked.resume(action="duplicate")

    with runtime.schema_engine.connect() as connection:
        delivered = connection.execute(
            text(
                "SELECT count(*) FROM dbos.notifications"
                " WHERE destination_uuid = :id AND topic = 'approve'"
            ),
            {"id": workflow_id},
        ).scalar_one()
    assert delivered == 1

    parked = await _wait_for_run(
        runtime.engine,
        workflow_id,
        lambda run: (
            run.state in (RunState.PARKED, RunState.FINISHED)
            and run.input_requested_at != first_asked_at
        ),
    )
    assert parked.state == RunState.PARKED
    assert "round1:first" in SINK

    second_asked_at = parked.input_requested_at
    await parked.resume(action="second")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: "gate:completed" in SINK)
    assert SINK.count("gate:completed") == 1
    await asyncio.sleep(0.2)
    await DBOS.resume_workflow_async(workflow_id)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert SINK.count("gate:completed") == 2
    async with get_session(runtime.engine) as session:
        events = list(
            await session.scalars(
                select(Event).where(Event.payload["run"].astext == workflow_id).order_by(Event.id)
            )
        )
    requests = [event for event in events if event.type == "workflow.parked"]
    receipts = [
        event for event in events if event.type == "workflow.running" and "result" in event.payload
    ]
    rounds = [first_asked_at.isoformat(), second_asked_at.isoformat()]
    assert [event.payload["input_requested_at"] for event in requests] == rounds
    assert [event.payload["input_requested_at"] for event in receipts] == rounds
    assert [event.payload["result"] for event in receipts] == [
        {"answered_by": "", "action": "first"},
        {"answered_by": "", "action": "second"},
    ]
    assert "round2:second" in SINK
    assert "round2:duplicate" not in SINK

    assert "gate-journal:['first', 'second']" in SINK


async def test_a_fatal_error_fails_the_run_with_its_reason(runtime):
    workflow_id = await runtime.SampleFlow.start(subject=Widget(id=222222), repo="owner/app")
    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.input_gate == "approve"
    )

    await parked.resume(action="close")
    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert failed.failure == "closed at review"
    assert failed.failure_kind == FailureKind.FATAL


@pytest.mark.parametrize(
    ("returned", "stored"),
    [
        (Decision(action="ok"), {"action": "ok"}),
        # The keys keep their order, which a page shows.
        ({"when": datetime(2026, 1, 2, tzinfo=UTC), "a": (1, 2)}, None),
        (["one", 2], ["one", 2]),
        ("done", "done"),
        (0, 0),
        (None, None),
    ],
    ids=["model", "dict", "list", "text", "zero", "nothing"],
)
async def test_each_run_keeps_what_it_returned_as_json(
    runtime, declared_workflows, returned, stored
):
    class ReturningFlow(Workflow):
        async def run_multistep(self) -> object:
            return returned

    class ReturningOnWidget(Workflow):
        subject = Widget

        async def run_multistep(self) -> object:
            return returned

    if type(returned) is dict:
        stored = {"when": "2026-01-02T00:00:00Z", "a": [1, 2]}
    finished = []
    for workflow, subject in ((ReturningFlow, None), (ReturningOnWidget, Widget(id=7))):
        run_id = await workflow.start(subject=subject)
        async with get_session(runtime.engine) as session, asyncio.timeout(15):
            finished.append(await Run.wait_for_end(session, run_id))

    assert [(run.state, run.failure, run.failure_kind) for run in finished] == [
        (RunState.FINISHED, None, None)
    ] * 2
    assert [json.dumps(run.result) for run in finished] == [json.dumps(stored)] * 2
    async with get_session(runtime.engine) as session:
        event = await session.scalar(
            select(Event).where(
                Event.type == "workflow.finished", Event.payload["run"].astext == finished[1].id
            )
        )
    assert event.payload.get("result") == (stored if type(stored) is dict else None)


@pytest.mark.parametrize(
    ("returned", "reason"),
    [
        (Widget(id=1), "Unable to serialize unknown type: <class 'test_durable_sdk.Widget'>"),
        ({"score": float("nan")}, "Out of range float values are not JSON compliant"),
        (b"\xff", "'utf-8' codec can't decode byte 0xff in position 0"),
    ],
    ids=["row", "nan", "bytes"],
)
async def test_a_run_whose_result_is_not_json_fails_with_the_reason(
    runtime, declared_workflows, returned, reason
):
    class OpaqueFlow(Workflow):
        subject = Widget

        @step
        async def work(self) -> None:
            pass

        async def run_multistep(self) -> object:
            await self.work()
            return returned

    run_id = await OpaqueFlow.start(subject=Widget(id=4242))
    async with get_session(runtime.engine) as session, asyncio.timeout(15):
        failed = await Run.wait_for_end(session, run_id)
        events = await session.scalars(
            select(Event).where(Event.payload["run"].astext == run_id).order_by(Event.id)
        )
        [_, event] = events

    assert (failed.state, failed.result) == (RunState.FAILED, None)
    assert (failed.failure_kind, failed.failure_code) == (FailureKind.FATAL, "result_not_json")
    assert failed.failure.startswith(
        "The workflow 'durable_sdk.opaque_flow' did its work, and it returned a value that is "
        f"not JSON: {reason}"
    )
    assert failed.failure.endswith(". Return None, a model, or a JSON value.")
    assert (event.type, event.payload["failure_code"]) == ("workflow.failed", "result_not_json")
    [notification] = await _wait_for_notifications(runtime.engine, run_id)
    assert reason in notification.body


async def test_a_test_of_a_workflow_fails_on_a_result_that_fails_its_run(
    runtime, declared_workflows
):
    class OpaqueFlow(Workflow):
        async def run(self) -> object:
            return Widget(id=1)

    async with session_scope(runtime.engine):
        with pytest.raises(ResultNotJson, match="Unable to serialize unknown type"):
            await run_workflow(OpaqueFlow)


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (HarnessTimeoutError("The model gave no answer."), FailureKind.HARNESS),
        (RuntimeError("The disk is full."), FailureKind.CRASH),
    ],
    ids=["harness", "crash"],
)
async def test_a_failed_run_says_what_kind_of_error_stopped_it(
    runtime, declared_workflows, error, kind
):
    class FailingFlow(Workflow):
        async def run_multistep(self) -> None:
            raise error

    run_id = await FailingFlow.start(subject=None)
    async with get_session(runtime.engine) as session, asyncio.timeout(15):
        failed = await Run.wait_for_end(session, run_id)

    assert (failed.failure_kind, failed.failure) == (kind, str(error))


async def test_a_run_and_its_retry_keep_the_arguments_of_the_start(runtime, declared_workflows):
    class InputFlow(Workflow):
        async def run(self, repo: str, limit: float = 1.5) -> None:
            raise FatalError(f"no access to {repo}")

    run_id = await InputFlow.start(subject=None, repo="owner/app", limit=float("inf"))
    async with session_scope(runtime.engine) as session, asyncio.timeout(15):
        failed = await Run.wait_for_end(session, run_id)
        retry_id = await failed.retry()
    async with get_session(runtime.engine) as session, asyncio.timeout(15):
        retried = await Run.wait_for_end(session, retry_id)

    # JSON has no Infinity. The body still takes the value that DBOS keeps.
    assert failed.input == {
        "repo": "owner/app",
        "limit": None,
        "__account_id__": failed.account_id,
        "__unattended__": True,
        "__release__": failed.release_id,
    }
    assert retried.input == failed.input


async def test_a_retry_after_the_recorded_end_keeps_the_result(
    runtime, declared_workflows, monkeypatch
):
    calls = []

    class ReportedFlow(Workflow):
        @step
        async def work(self) -> str:
            calls.append("work")
            return "the report"

        async def run_multistep(self) -> str:
            return await self.work()

    async def report_result(session, run, *, result):
        raise RuntimeError("The chat is offline.")

    account_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
    async with session_scope(runtime.engine) as session:
        conversation = await Conversation.create(session, account_id=account_id)
    token = current_conversation_id.set(conversation.id)
    try:
        with monkeypatch.context() as patch:
            patch.setattr("druks.workflows.report_result", report_result)
            patch.setattr("druks.workflows._IO_RETRIES", {})
            with confirmed_start():
                run_id = await ReportedFlow.start(subject=None)
            async with session_scope(runtime.engine) as session, asyncio.timeout(15):
                failed = await Run.wait_for_end(session, run_id)
    finally:
        current_conversation_id.reset(token)
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_id)).retry()
    async with get_session(runtime.engine) as session, asyncio.timeout(15):
        retried = await Run.wait_for_end(session, retry_id)

    assert (failed.state, failed.result) == (RunState.FAILED, "the report")
    assert (retried.state, retried.result) == (RunState.FINISHED, "the report")
    assert calls == ["work"]


async def test_a_run_from_before_druks_kept_outcomes_replays_and_keeps_its_result(
    runtime, declared_workflows
):
    class OlderFlow(Workflow):
        subject = Widget

        @step
        async def plan(self) -> str:
            return "the plan"

        async def run_multistep(self) -> str:
            plan = await self.plan()
            await Review.wait()
            return plan

    run_id = await OlderFlow.start(subject=Widget(id=515151))
    await _wait_for_run(runtime.engine, run_id, lambda run: run.input_gate == "review")
    await DBOS.cancel_workflow_async(run_id)
    async with runtime.engine.begin() as connection:
        await connection.execute(update(Run).where(Run.id == run_id).values(input=None))
    await DBOS.resume_workflow_async(run_id)
    parked = await _wait_for_run(runtime.engine, run_id, lambda run: run.state == RunState.PARKED)
    await parked.resume(action="go")
    async with get_session(runtime.engine) as session, asyncio.timeout(15):
        finished = await Run.wait_for_end(session, run_id)

    assert (finished.state, finished.result) == (RunState.FINISHED, "the plan")
    # A run that waited through an upgrade replays these names in this order. A change of
    # one fails that run.
    steps = await DBOS.list_workflow_steps_async(run_id, load_output=False)
    assert [step["function_name"] for step in steps] == [
        "run.running",
        "run.running:propagate",
        "durable_sdk.older_flow.plan",
        "review._on_wait",
        "run.parked",
        "run.parked:propagate",
        "notifications.gate_park",
        "DBOS.recv",
        "DBOS.sleep",
        "run.running",
        "run.running:propagate",
        "run.finished",
        "run.finished:propagate",
    ]


async def test_a_run_that_stops_after_its_body_returned_records_its_result_one_time(
    runtime, declared_workflows, monkeypatch
):
    worked, stops = [], []

    class ReportFlow(Workflow):
        subject = Widget

        @step
        async def work(self) -> str:
            worked.append(self.workflow_id)
            return "the report"

        async def run_multistep(self) -> dict:
            return {"text": await self.work(), "pages": 2}

    async def stop_once(workflow_id, state, **event):
        if state == RunState.FINISHED and not stops:
            stops.append(event["facts"]["result"])
            # The process stops between the return of the body and the record of the end.
            raise asyncio.CancelledError
        await emit(workflow_id, state, **event)

    emit = workflows._emit_run_event
    monkeypatch.setattr(workflows, "_emit_run_event", stop_once)
    run_id = await ReportFlow.start(subject=Widget(id=616161))
    await _wait_for_run(runtime.engine, run_id, lambda run: stops)
    async with get_session(runtime.engine) as session, asyncio.timeout(15):
        assert await Run.list_results(session, [run_id]) == {}
        await DBOS.resume_workflow_async(run_id)
        finished = await Run.wait_for_end(session, run_id)
        events = await session.scalars(
            select(Event.payload["result"]).where(
                Event.type == "workflow.finished", Event.payload["run"].astext == run_id
            )
        )

        assert finished.state == RunState.FINISHED
        assert json.dumps(finished.result) == json.dumps(stops[0])
        assert events.all() == stops
    assert worked == [run_id]
    steps = await DBOS.list_workflow_steps_async(run_id, load_output=False)
    assert [step["function_name"] for step in steps] == [
        "run.running",
        "run.running:propagate",
        "durable_sdk.report_flow.work",
        "run.finished",
        "run.finished:propagate",
    ]


async def _replay_on(workflow_id: str, flow: type[Workflow], body, monkeypatch) -> None:
    """Replay the run on ``body`` as its new code, as a recovery after a restart does."""
    monkeypatch.setattr(flow, "run_multistep", body)
    await DBOS.cancel_workflow_async(workflow_id)
    await DBOS.resume_workflow_async(workflow_id)


async def test_a_waiting_run_from_before_subjects_named_their_app_replays_and_finishes(runtime):
    workflow_id = await runtime.SampleFlow.start(subject=Widget(id=242424), repo="owner/app")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED)
    await DBOS.cancel_workflow_async(workflow_id)
    serializer = DefaultSerializer()
    async with runtime.engine.begin() as connection:
        saved = await connection.scalar(
            text("SELECT inputs FROM dbos.workflow_input WHERE workflow_uuid = :id"),
            {"id": workflow_id},
        )
        inputs = serializer.deserialize(saved)
        del inputs["args"][0]["app"]
        await connection.execute(
            text("UPDATE dbos.workflow_input SET inputs = :inputs WHERE workflow_uuid = :id"),
            {"id": workflow_id, "inputs": serializer.serialize(inputs)},
        )

    await DBOS.resume_workflow_async(workflow_id)
    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    await parked.resume(action="merge")

    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)


async def _record_step_changes(engine) -> None:
    async with session_scope(engine):
        await record_step_changes._function()


class Review(Gate):
    name = "review"
    action: str = ""


async def test_a_run_whose_steps_changed_while_it_waited_fails_with_the_reason(
    runtime, declared_workflows, monkeypatch
):
    calls = []

    class ChangedFlow(Workflow):
        subject = Widget

        @step
        async def prepare(self) -> None:
            calls.append("prepare")

        @step
        async def plan(self) -> None:
            calls.append("plan")

        @step
        async def implement(self) -> None:
            calls.append("implement")

        async def run_multistep(self) -> None:
            await self.prepare()
            await self.plan()
            await self.implement()
            await Review.wait()

    async def implement_first(self) -> None:
        await self.prepare()
        await self.implement()
        await self.plan()
        await Review.wait()

    workflow_id = await ChangedFlow.start(subject=Widget(id=232323))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.input_gate == "review")
    await _replay_on(workflow_id, ChangedFlow, implement_first, monkeypatch)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED)

    await _record_step_changes(runtime.engine)
    await _record_step_changes(runtime.engine)

    # The record saves the failure before it writes the notification, so the test waits
    # for the whole record.
    record = await DBOS.retrieve_workflow_async(f"{STEP_CHANGED_WORKFLOW}:{workflow_id}")
    await record.get_result()
    failed = await _get_run(runtime.engine, workflow_id)
    assert failed.input_gate is None
    assert failed.failure_kind == FailureKind.STEP_CHANGED
    assert failed.failure == STEP_CHANGED_FAILURE.format(
        recorded="durable_sdk.changed_flow.plan",
        expected="durable_sdk.changed_flow.implement",
    )
    # record_step_change commits the failure in one step and the notification in a later one.
    [notification] = await _wait_for_notifications(runtime.engine, workflow_id)
    assert failed.failure in notification.body
    async with get_session(runtime.engine) as session:
        events = await session.scalars(
            select(Event.type).where(Event.payload["run"].astext == workflow_id)
        )
        assert list(events).count("workflow.failed") == 1

    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, workflow_id)).retry()
    await _wait_for_run(runtime.engine, retry_id, lambda run: run.input_gate == "review")
    assert calls == ["prepare", "plan", "implement", "implement", "plan"]


async def test_a_retry_before_the_record_goes_on_from_the_changed_step(
    runtime, declared_workflows, monkeypatch
):
    calls = []

    class ShrinkingFlow(Workflow):
        subject = Widget

        @step
        async def prepare(self) -> None:
            calls.append("prepare")

        @step
        async def plan(self) -> None:
            calls.append("plan")

        @step
        async def implement(self) -> None:
            calls.append("implement")

        async def run_multistep(self) -> None:
            await self.prepare()
            await self.plan()
            await self.implement()
            await Review.wait()

    async def only_prepare(self) -> None:
        await self.prepare()

    workflow_id = await ShrinkingFlow.start(subject=Widget(id=272727))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.input_gate == "review")
    # The end of the run meets the step that the new code dropped.
    await _replay_on(workflow_id, ShrinkingFlow, only_prepare, monkeypatch)

    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert (failed.failure, failed.failure_kind) == (None, FailureKind.STEP_CHANGED)
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, workflow_id)).retry()
    await _wait_for_run(runtime.engine, retry_id, lambda run: run.state == RunState.FINISHED)
    assert calls == ["prepare", "plan", "implement"]


async def test_the_retry_of_a_run_whose_own_error_met_a_changed_step_fails_with_that_error(
    runtime, declared_workflows, monkeypatch
):
    class RefusingFlow(Workflow):
        subject = Widget

        @step
        async def plan(self) -> None:
            pass

        async def run_multistep(self) -> None:
            await self.plan()
            await Review.wait()

    async def refuse(self) -> None:
        await self.plan()
        raise FatalError("the plan is out of date")

    workflow_id = await RefusingFlow.start(subject=Widget(id=242424))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.input_gate == "review")
    await _replay_on(workflow_id, RefusingFlow, refuse, monkeypatch)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED)
    await _record_step_changes(runtime.engine)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.failure)

    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, workflow_id)).retry()
    retried = await _wait_for_run(
        runtime.engine, retry_id, lambda run: run.state == RunState.FAILED
    )
    assert retried.failure == "the plan is out of date"


async def test_a_retried_or_day_old_run_on_a_changed_step_is_not_recorded(
    runtime, declared_workflows, monkeypatch
):
    class PlannedFlow(Workflow):
        subject = Widget

        @step
        async def plan(self) -> None:
            pass

        @step
        async def implement(self) -> None:
            pass

        async def run_multistep(self) -> None:
            await self.plan()
            await Review.wait()

    async def implement_first(self) -> None:
        await self.implement()
        await Review.wait()

    retried_id = await PlannedFlow.start(subject=Widget(id=252525))
    old_id = await PlannedFlow.start(subject=Widget(id=262626))
    for workflow_id in (retried_id, old_id):
        await _wait_for_run(runtime.engine, workflow_id, lambda run: run.input_gate == "review")
    for workflow_id in (retried_id, old_id):
        await _replay_on(workflow_id, PlannedFlow, implement_first, monkeypatch)
        await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED)
    async with session_scope(runtime.engine) as session:
        await (await session.get(Run, retried_id)).retry()
    a_day_ago = int((datetime.now(UTC) - timedelta(days=1, minutes=1)).timestamp() * 1000)
    with runtime.schema_engine.begin() as connection:
        connection.execute(
            text("UPDATE dbos.workflow_status SET updated_at = :at WHERE workflow_uuid = :id"),
            {"at": a_day_ago, "id": old_id},
        )

    async with session_scope(runtime.engine) as session:
        listed = [run.id for run in await Run.list_step_changed(session)]
    assert retried_id not in listed
    assert old_id not in listed


async def test_a_run_fails_with_the_changed_step_of_a_run_that_it_waited_for(
    runtime, declared_workflows
):
    calls = []

    class WaitingFlow(Workflow):
        @step
        async def plan(self) -> None:
            calls.append("plan")

        async def run_multistep(self) -> None:
            await self.plan()
            # A run that waits for another run gets the other run's error from its result.
            raise dbos_error.DBOSUnexpectedStepError(
                "other-run", 99, "other.implement", "other.plan"
            )

    workflow_id = await WaitingFlow.start(subject=None)

    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert "other.plan" in failed.failure
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, workflow_id)).retry()
    await _wait_for_run(runtime.engine, retry_id, lambda run: run.state == RunState.FAILED)
    assert calls == ["plan", "plan"]


async def test_signed_out_run_fails_and_marks_the_profile_stale(runtime, declared_workflows):
    async with get_session(runtime.engine) as session:
        account = await Account.get_or_create(session, "owner@example.com")
        profile = await BrowserProfile.create(
            session, account=account, site="acme.example", is_read_only=True
        )
        await session.commit()

    class BounceFlow(Workflow):
        async def run(self) -> None:
            error = BrowserSessionSignedOutError("the site bounced the login")
            error.profile_id = profile.id
            raise error

    workflow_id = await BounceFlow.start(subject=None)
    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert failed.failure == "the site bounced the login"
    assert failed.failure_code == "browser_session_signed_out"
    async with get_session(runtime.engine) as session:
        stored = await session.get(BrowserProfile, profile.id)
    assert stored.status == BrowserSessionStatus.STALE.value


async def test_subjectless_gate_fails_loudly(runtime):
    workflow_id = await runtime.SubjectlessConfirmFlow.start(subject=None)
    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert failed.failure
    assert "'confirm'" in failed.failure
    assert "subjectless" in failed.failure
    assert not failed.input_gate


async def test_subject_gate_parks_unchanged(runtime):
    workflow_id = await runtime.ConfirmFlow.start(subject=Widget(id=636363))
    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    assert parked.input_gate == "confirm"

    with runtime.schema_engine.connect() as connection:
        attributes = connection.execute(
            select(workflow_status.c.attributes).where(
                workflow_status.c.workflow_uuid == workflow_id
            )
        ).scalar_one()
    assert attributes == {
        "subject_app": "durable_sdk",
        "subject_type": "widget",
        "subject_id": "636363",
        "subject_key": "W-636363",
    }

    await parked.resume(action="go")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert "confirmed:go" in SINK


async def test_subjectless_review_fails_loudly(runtime):
    workflow_id = await runtime.ReviewFlow.start(subject=None)
    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert failed.failure
    assert "'review'" in failed.failure


def _holds_a_connection() -> bool:
    return db_session.registry.has() and db_session().in_transaction()


def _fake_ephemeral_returning(output: dict, *, seen: list[dict], held: list[bool]):
    @contextlib.asynccontextmanager
    async def _fake_ephemeral(self, **_kwargs):
        async def _run_agent(_harness, _manifest, **kwargs):
            seen.append(kwargs)

            held.append(_holds_a_connection())

            return AgentResult(
                output=output,
                run_id=kwargs["call_id"],
                sandbox_host_id="host-test",
                model="claude",
                agent=kwargs["agent"],
                status=AgentCallStatus.SUCCEEDED,
                started_at=datetime.now(UTC),
            )

        # Neither the boot nor the run is inside a unit of work.
        held.append(_holds_a_connection())
        yield SimpleNamespace(run_agent=_run_agent, id="host-test")

    return _fake_ephemeral


async def _fake_template(*_args, **_kwargs):
    async def render_async(**_context):
        return "PROMPT"

    return SimpleNamespace(render_async=render_async)


@pytest.mark.parametrize("flow", ["AgentFlow", "AgentBodyFlow"])
async def test_a_cancel_stops_the_agent_call_that_is_running(runtime, monkeypatch, flow):
    """A cancel reaches the wait of the agent call: in a ``run()`` body, which is one
    step, and in a ``run_multistep()`` body, where the call is a step of its own."""

    @contextlib.asynccontextmanager
    async def _fake_ephemeral(self, **_kwargs):
        async def _run_agent(_harness, _manifest, **_kwargs):
            SINK.append("agent:started")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                SINK.append("agent:stopped")
                raise

        yield SimpleNamespace(run_agent=_run_agent, id="host-test")

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", _fake_ephemeral)
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    SINK.clear()

    workflow_id = await getattr(runtime, flow).start(subject=None, repo="owner/app")
    async with asyncio.timeout(15):
        while "agent:started" not in SINK:
            await asyncio.sleep(0.1)
        await DBOS.cancel_workflow_async(workflow_id)
        while "agent:stopped" not in SINK:
            await asyncio.sleep(0.1)


@pytest.mark.parametrize("ending", [RunState.FINISHED, RunState.FAILED, RunState.CANCELLED])
async def test_a_run_that_has_a_rig_keeps_its_ending_and_its_rig_key_ends(
    runtime, monkeypatch, ending
):
    """The run revokes its rig key in the workflow body, where DBOS refuses a call of its
    client and starts no step once a person cancelled the run."""

    @contextlib.asynccontextmanager
    async def _fake_ephemeral(self, **_kwargs):
        async def _run_agent(_harness, _manifest, **kwargs):
            if ending == RunState.CANCELLED:
                SINK.append("rig-agent:started")
                await asyncio.Event().wait()
            return AgentResult(
                output={"action": "go"},
                run_id=kwargs["call_id"],
                sandbox_host_id="host-test",
                model="claude",
                agent=kwargs["agent"],
                status=AgentCallStatus.SUCCEEDED,
                started_at=datetime.now(UTC),
            )

        yield SimpleNamespace(run_agent=_run_agent, id="host-test")

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", _fake_ephemeral)
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    settings = get_settings().model_copy(update={"urls": Urls(mcp_url="http://100.64.0.5/mcp")})
    monkeypatch.setattr("druks.mcp.inbound.get_settings", lambda: settings)
    SINK.clear()

    workflow_id = await runtime.RigFlow.start(subject=None, ending=ending.value)
    if ending == RunState.CANCELLED:
        async with asyncio.timeout(15):
            while "rig-agent:started" not in SINK:
                await asyncio.sleep(0.1)
        async with session_scope(runtime.engine) as session:
            await (await session.get(Run, workflow_id)).cancel()

    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == ending)
    if ending == RunState.FAILED:
        # DBOS holds the error of the run, not an error of the run's end.
        handle = await DBOS.retrieve_workflow_async(workflow_id)
        with pytest.raises(FatalError, match="failed with its rig"):
            await asyncio.wait_for(handle.get_result(), timeout=15)
    # A cancelled run has its state before its body ends.
    async with asyncio.timeout(15):
        while True:
            async with get_session(runtime.engine) as session:
                row = await session.scalar(
                    select(VaultSecret).where(
                        VaultSecret.audience == Audience.mcp(f"{RIG_SERVER_NAME} {workflow_id}")
                    )
                )
                key = await PersonalAccessToken.get_for_prefix(
                    session, row.identity["token_prefix"]
                )
            if row.revoked_at and key.status == "revoked":
                break
            await asyncio.sleep(0.1)


async def test_an_agent_call_is_recorded_on_its_run_with_its_accounts_subscription(
    runtime, monkeypatch
):
    seen: list[dict] = []
    held: list[bool] = []

    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({"action": "stop"}, seen=seen, held=held),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)

    workflow_id = await runtime.AgentFlow.start(subject=None, repo="owner/app")
    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert failed.failure == "stopped by agent"
    assert "instep-journal:0" in SINK
    assert seen[0]["artifact_dir"].name == f"run-{workflow_id}"
    assert seen[0]["agent"] == DurableSdk.decider.id
    async with get_session(runtime.engine) as session:
        recorded = list(
            await session.scalars(select(AgentCall).where(AgentCall.run_id == workflow_id))
        )

    assert recorded[0].id == seen[0]["call_id"]
    account_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
    assert failed.account_id == account_id
    assert recorded[0].subscription.account_id == account_id
    assert not recorded[0].api_key_id
    assert held == [False, False]


@pytest.mark.parametrize("harness", get_harnesses(), ids=attrgetter("name"))
async def test_an_agent_call_keeps_the_name_of_the_harness_that_ran_it(
    runtime, monkeypatch, harness
):
    get_config = Instruction._get_config

    async def _get_config(self, *args, **kwargs):
        config = await get_config(self, *args, **kwargs)
        return replace(config, harness_class=harness, model=harness.default_model)

    monkeypatch.setattr(Instruction, "_get_config", _get_config)
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({"action": "ship"}, seen=[], held=[]),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)

    workflow_id = await runtime.AgentFlow.start(subject=None, repo="owner/app")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    async with get_session(runtime.engine) as session:
        [call] = await session.scalars(select(AgentCall).where(AgentCall.run_id == workflow_id))

    assert call.harness == harness.name


async def test_body_level_agent_output_lands_on_the_journal(runtime, monkeypatch):
    seen: list[dict] = []
    held: list[bool] = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({"action": "ship"}, seen=seen, held=held),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)

    workflow_id = await runtime.AgentBodyFlow.start(subject=None, repo="owner/app")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert "body-journal:1:ship" in SINK


def _fake_ephemeral_refusing_for_credit(refusals: int, *, attempts: list[datetime]):
    """A box whose first ``refusals`` agent calls the provider refuses, because the credit
    of the API key is used up. The calls after them succeed. Each call adds its time to
    ``attempts``."""

    @contextlib.asynccontextmanager
    async def _fake_ephemeral(self, **_kwargs):
        async def _run_agent(_harness, _manifest, **kwargs):
            attempts.append(datetime.now(UTC))
            is_refused = len(attempts) <= refusals
            return AgentResult(
                output=None if is_refused else {"action": "ship"},
                run_id=kwargs["call_id"],
                sandbox_host_id="host-test",
                model="claude",
                agent=kwargs["agent"],
                status=AgentCallStatus.FAILED if is_refused else AgentCallStatus.SUCCEEDED,
                started_at=datetime.now(UTC),
                error=HarnessCreditError("Credit balance is too low") if is_refused else None,
            )

        yield SimpleNamespace(run_agent=_run_agent, id="host-test", work_root="/root/work")

    return _fake_ephemeral


async def _bill_an_api_key(engine, monkeypatch) -> AsyncMock:
    """Make the agent calls of the test bill the Anthropic key of the installation. Return
    the check of its credit, which gets no answer."""
    check = AsyncMock(return_value=CreditAnswer.UNKNOWN)
    monkeypatch.setattr(ModelCredit, "_check", check)
    audience = Audience.provider("anthropic")
    async with session_scope(engine) as session:
        admin = await Account.get_or_create(session, "op@example.com")
        await VaultSecret.paste(session, audience, "test-key", pasted_by=admin)
    get_config = Instruction._get_config

    async def _get_config(self, session, **kwargs):
        config = await get_config(self, session, **kwargs)
        key = await VaultSecret.lookup(session, SecretKind.STATIC, audience)
        return replace(config, subscription=None, api_key=key, billing="api_key")

    monkeypatch.setattr(Instruction, "_get_config", _get_config)
    return check


async def test_a_run_waits_for_credit_and_finishes_when_the_key_has_credit(runtime, monkeypatch):
    await _bill_an_api_key(runtime.engine, monkeypatch)
    attempts: list[datetime] = []
    reaped: list[str] = []

    async def reap(self, *, is_ending: bool = False) -> None:
        reaped.append(self.workflow_id)

    monkeypatch.setattr(Workflow, "_reap_run", reap)
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_refusing_for_credit(2, attempts=attempts),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    monkeypatch.setattr(ModelCredit, "hold_seconds", 1)

    workflow_id = await runtime.AgentBodyFlow.start(subject=None, repo="owner/app")

    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    # Each of the two waits releases the sandbox, and so does the end of the run. A run that
    # another test left can end meanwhile.
    assert len(attempts) == 3
    assert reaped.count(workflow_id) == 3
    async with get_session(runtime.engine) as session:
        failure_codes = await session.scalars(
            select(AgentCall.failure_code).where(AgentCall.run_id == workflow_id)
        )
        assert sorted(failure_codes) == ["", "credit_exhausted", "credit_exhausted"]


async def test_a_run_that_waits_for_credit_continues_when_a_check_finds_some(runtime, monkeypatch):
    check = await _bill_an_api_key(runtime.engine, monkeypatch)
    check.return_value = CreditAnswer.REFUSED
    attempts: list[datetime] = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_refusing_for_credit(1, attempts=attempts),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    workflow_id = await runtime.AgentBodyFlow.start(subject=None, repo="owner/app")
    async with asyncio.timeout(15):
        while await DBOS.get_event_async(workflow_id, "waiting_on", timeout_seconds=0) != (
            "agents.quota"
        ):
            await asyncio.sleep(0.05)
    await _wait_for_phase(workflow_id, "waiting_for_credit")

    async with session_scope(runtime.engine):
        await recheck_credit._function()
    assert await get_run_phase(workflow_id) == "waiting_for_credit"
    assert len(attempts) == 1

    check.return_value = CreditAnswer.ACCEPTED
    async with session_scope(runtime.engine):
        await recheck_credit._function()
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert len(attempts) == 2


async def test_a_cancel_ends_a_run_that_waits_for_credit(runtime, monkeypatch):
    await _bill_an_api_key(runtime.engine, monkeypatch)
    attempts: list[datetime] = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_refusing_for_credit(1, attempts=attempts),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    workflow_id = await runtime.AgentBodyFlow.start(subject=None, repo="owner/app")
    await _wait_for_phase(workflow_id, "waiting_for_credit")

    async with session_scope(runtime.engine) as session:
        await (await session.get(Run, workflow_id)).cancel()

    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.CANCELLED)
    # The call that would succeed never starts.
    await asyncio.sleep(0.5)
    assert len(attempts) == 1


async def test_a_wait_for_credit_keeps_its_time_and_its_reports_after_a_restart(
    runtime, monkeypatch
):
    await _bill_an_api_key(runtime.engine, monkeypatch)
    attempts: list[datetime] = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_refusing_for_credit(1, attempts=attempts),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    monkeypatch.setattr(ModelCredit, "hold_seconds", 4)
    reports: list[str] = []

    async def report_wait(session, run, *, body) -> None:
        reports.append(body)

    async def report_resume(session, run) -> None:
        reports.append("resumed")

    monkeypatch.setattr("druks.workflows.report_wait", report_wait)
    monkeypatch.setattr("druks.workflows.report_resume", report_resume)
    account_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
    async with session_scope(runtime.engine) as session:
        conversation = await Conversation.create(session, account_id=account_id, body="Decide")
    token = current_conversation_id.set(conversation.id)
    try:
        with confirmed_start():
            workflow_id = await runtime.AgentBodyFlow.start(subject=None, repo="owner/app")
    finally:
        current_conversation_id.reset(token)
    await _wait_for_phase(workflow_id, "waiting_for_credit")
    # The process stops three seconds into the wait of four, and it starts again.
    await asyncio.sleep(3)

    await DBOS.cancel_workflow_async(workflow_id)
    await DBOS.resume_workflow_async(workflow_id)

    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    # The run keeps the end of its wait, so the call runs four seconds after the refusal.
    # A new wait would end seven seconds after it.
    [refused, retried] = attempts
    assert timedelta(seconds=4) <= retried - refused < timedelta(seconds=6.5)
    assert reports == [CREDIT_WAIT_MESSAGE, "resumed"]
    async with get_session(runtime.engine) as session:
        told = await session.scalars(
            select(Notification.account_id).where(
                Notification.run_id == workflow_id, Notification.reason == "run.credit_wait"
            )
        )
        admins = await Account.list_admins(session)
        assert sorted(told) == sorted(admin.id for admin in admins)


async def test_durable_task_enqueue(runtime):
    SINK.clear()
    await runtime.record_task.enqueue(repo="owner/queued")
    deadline = asyncio.get_event_loop().time() + 15
    while "task:owner/queued" not in SINK and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    assert "task:owner/queued" in SINK


async def test_a_task_enqueued_in_a_transaction_that_rolls_back_queues_nothing(runtime):
    queued = (
        select(func.count())
        .select_from(workflow_status)
        .where(column("name") == runtime.record_task.name)
    )
    with runtime.schema_engine.connect() as connection:
        before = connection.scalar(queued)
    with pytest.raises(RuntimeError):
        async with session_scope(runtime.engine):
            await runtime.record_task.enqueue(repo="owner/rolled-back")
            raise RuntimeError
    with runtime.schema_engine.connect() as connection:
        assert connection.scalar(queued) == before


async def test_durable_task_retries(runtime):
    global TASK_RETRY_ATTEMPTS
    TASK_RETRY_ATTEMPTS = 0
    SINK.clear()
    await runtime.retry_task.enqueue()
    deadline = asyncio.get_event_loop().time() + 15
    while "task:retried" not in SINK and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    assert "task:retried" in SINK


async def test_step_retries(runtime):
    global STEP_RETRY_ATTEMPTS
    STEP_RETRY_ATTEMPTS = 0
    SINK.clear()
    workflow_id = await runtime.RetryingStepFlow.start(subject=None)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert "step:retried" in SINK


async def _list_checkpoints(engine, workflow_id: str) -> list[str]:
    await _wait_for_run(engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    return [row["function_name"] for row in await DBOS.list_workflow_steps_async(workflow_id)]


async def test_the_checkpoints_of_an_ordinary_workflow(runtime, declared_workflows):
    done: list[str] = []

    # A run in flight replays by these names, in this order.
    class Measured:
        @step
        async def measure(self) -> None:
            done.append("measured")

    class OrdinaryFlow(Measured, Workflow):
        @step
        async def fetch(self) -> str:
            return "page"

        @step(name="page.save", retries=1)
        async def save(self, page: str) -> None:
            done.append(f"saved:{page}")

        async def run_multistep(self) -> None:
            await self.measure()
            await self.save(await self.fetch())

    class HeirFlow(OrdinaryFlow):
        @step
        async def check(self) -> None: ...

        async def run_multistep(self) -> None:
            await self.check()
            await self.fetch()

    class OneOperationFlow(Workflow):
        async def run(self, page: str) -> None: ...

    ordinary_id = await OrdinaryFlow.start(subject=None)
    heir_id = await HeirFlow.start(subject=None)
    operation_id = await OneOperationFlow.start(subject=None, page="a")

    # A step of a class that is not a workflow is a plain call.
    assert await _list_checkpoints(runtime.engine, ordinary_id) == [
        "run.running",
        "durable_sdk.ordinary_flow.fetch",
        "durable_sdk.ordinary_flow.page.save",
        "run.finished",
    ]
    assert done == ["measured", "saved:page"]
    # A step that a workflow takes from another workflow keeps the kind of that one.
    assert await _list_checkpoints(runtime.engine, heir_id) == [
        "run.running",
        "durable_sdk.heir_flow.check",
        "durable_sdk.ordinary_flow.fetch",
        "run.finished",
    ]
    assert await _list_checkpoints(runtime.engine, operation_id) == [
        "run.running",
        "durable_sdk.one_operation_flow.run",
        "run.finished",
    ]


async def test_the_checkpoints_of_an_abstract_base_take_the_kind_of_each_workflow(
    runtime, declared_workflows
):
    done: list[str] = []

    class SharedFlow(Workflow):
        abstract = True

        @step
        async def fetch(self) -> str:
            return "page"

        @step(name="page.save", retries=1)
        async def save(self, page: str) -> None:
            done.append(f"{self.kind}:{page}")

        async def run_multistep(self) -> None:
            await self.save(await self.fetch())

    class PlainFlow(SharedFlow):
        pass

    class CheckedFlow(SharedFlow):
        @step
        async def check(self, page: str) -> str:
            return f"checked {page}"

        # The step of the base is a plain call here. This step is the checkpoint.
        @step
        async def fetch(self) -> str:
            return f"new {await super().fetch()}"

        async def run_multistep(self) -> None:
            await self.save(await self.check(await self.fetch()))

    plain_id = await PlainFlow.start(subject=None)
    checked_id = await CheckedFlow.start(subject=None)

    assert await _list_checkpoints(runtime.engine, plain_id) == [
        "run.running",
        "durable_sdk.plain_flow.fetch",
        "durable_sdk.plain_flow.page.save",
        "run.finished",
    ]
    assert await _list_checkpoints(runtime.engine, checked_id) == [
        "run.running",
        "durable_sdk.checked_flow.fetch",
        "durable_sdk.checked_flow.check",
        "durable_sdk.checked_flow.page.save",
        "run.finished",
    ]
    assert sorted(done) == [
        "durable_sdk.checked_flow:checked new page",
        "durable_sdk.plain_flow:page",
    ]


@pytest.mark.parametrize("is_base_first", [True, False])
async def test_an_abstract_base_beside_another_workflow_gives_its_steps(
    runtime, declared_workflows, is_base_first
):
    class DailyFlow(Workflow):
        @step
        async def fetch(self) -> None: ...

        async def run_multistep(self) -> None:
            await self.fetch()

    class NotifyingFlow(Workflow):
        abstract = True

        @step
        async def notify(self) -> None: ...

    bases = (NotifyingFlow, DailyFlow) if is_base_first else (DailyFlow, NotifyingFlow)

    class MixedFlow(*bases):
        async def run_multistep(self) -> None:
            await self.fetch()
            await self.notify()

    workflow_id = await MixedFlow.start(subject=None)

    assert await _list_checkpoints(runtime.engine, workflow_id) == [
        "run.running",
        "durable_sdk.daily_flow.fetch",
        "durable_sdk.mixed_flow.notify",
        "run.finished",
    ]


async def test_a_run_has_the_subject_and_the_dispatch_of_its_abstract_base(
    runtime, declared_workflows
):
    done: list[int] = []

    class SharedFlow(Workflow):
        abstract = True
        subject = Widget

        # Nothing here holds a session, so this read needs the one that Druks binds.
        @classmethod
        async def dispatch(cls) -> str:
            return await cls.start(subject=await db_session().get(Widget, 313131))

        async def run(self) -> None:
            done.append((await self.subject).id)

    class NightFlow(SharedFlow):
        pass

    workflow_id = await NightFlow.dispatch()
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    assert done == [313131]


async def test_an_abstract_base_starts_no_run(runtime):
    class SharedFlow(Workflow):
        abstract = True

        async def run(self) -> None: ...

    with pytest.raises(WorkflowError, match="SharedFlow is an abstract base"):
        await SharedFlow.start(subject=None)


async def test_the_checkpoints_of_a_class_that_type_makes_from_an_abstract_base(
    runtime, declared_workflows
):
    done: list[dict] = []

    # The loader of the manifest files makes its classes this way.
    class FileFlow(Workflow):
        abstract = True

        @step(name="run.values")
        async def read_values(self, inputs: dict) -> dict:
            return {"page": "one", **inputs}

        async def run_multistep(self, **inputs) -> None:
            values = await self.read_values(inputs)
            for name in self.step_names:
                values[name] = await getattr(self, f"step.{name}")(values)
                await getattr(self, f"step.{name}.write")(values)
            done.append(values)

    async def fetch(self, values: dict) -> str:
        return f"fetched {values['page']}"

    async def count(self, values: dict) -> int:
        return len(values["fetch"])

    async def write(self, values: dict) -> None: ...

    flow = type(
        "sweep-pages",
        (FileFlow,),
        {
            "__module__": __name__,
            "kind": "sweep-pages",
            "step_names": ["fetch", "count"],
            "step.fetch": step(fetch),
            "step.fetch.write": step(write),
            "step.count": step(count),
            "step.count.write": step(write),
            "_run_input_model": create_model("sweep-pages_input", page=(str, ...)),
        },
    )
    workflow_id = await flow.start({"page": "two"}, subject=None)

    assert await _list_checkpoints(runtime.engine, workflow_id) == [
        "run.running",
        "durable_sdk.sweep-pages.run.values",
        "durable_sdk.sweep-pages.step.fetch",
        "durable_sdk.sweep-pages.step.fetch.write",
        "durable_sdk.sweep-pages.step.count",
        "durable_sdk.sweep-pages.step.count.write",
        "run.finished",
    ]
    assert done == [{"page": "two", "fetch": "fetched two", "count": 11}]


async def test_db_session_on_a_task_with_no_bound_session_raises(runtime):
    async def read() -> None:
        db_session()

    with pytest.raises(SessionNotBoundError):
        await asyncio.create_task(read())


async def test_cancel_and_answer_bring_their_own_session(runtime):
    # A workflow body holds no session. It cancels a subject's run before it starts a
    # changed one. Both thus read as start() does.
    async def body() -> None:
        await runtime.SampleFlow.cancel(Widget(id=7))
        await runtime.SampleFlow.answer(Widget(id=7), "review")

    await asyncio.create_task(body())


async def test_body_starts_a_child_run(runtime):
    workflow_id = await runtime.ParentFlow.start(subject=None)
    await _wait_for_run(runtime.engine, workflow_id, lambda row: row.state == RunState.FINISHED)
    async with get_session(runtime.engine) as session:
        child_id = await session.scalar(select(Run.id).where(Run.kind == "durable_sdk.child_flow"))

    await _wait_for_run(runtime.engine, child_id, lambda row: row.state == RunState.FINISHED)
    assert "child:ran" in SINK


async def test_body_dispatches_a_sibling_through_its_policy(runtime):
    workflow_id = await runtime.DispatchingFlow.start(subject=None)
    await _wait_for_run(runtime.engine, workflow_id, lambda row: row.state == RunState.FINISHED)
    dispatched = next(entry for entry in SINK if entry.startswith("dispatched:"))
    run = await _wait_for_run(
        runtime.engine,
        dispatched.removeprefix("dispatched:"),
        lambda row: row.state == RunState.FINISHED,
    )
    assert run.subject_key == "W-616161"


async def test_enqueue_inside_a_step_fails_the_run(runtime):
    workflow_id = await runtime.EnqueueInStepFlow.start(subject=None)
    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert "inside a @step" in failed.failure


async def test_a_start_inside_a_step_fails_the_run_also_in_one_transaction(
    runtime, declared_workflows
):
    class StartedFlow(Workflow):
        async def run(self) -> None:
            pass

    class StartInStepFlow(Workflow):
        @step
        async def misuse(self) -> None:
            async with atomic():
                await StartedFlow.start(subject=None)

        async def run_multistep(self) -> None:
            await self.misuse()

    workflow_id = await StartInStepFlow.start(subject=None)
    failed = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.FAILED
    )
    assert "start() cannot run inside a @step" in failed.failure


async def test_a_body_enqueues_its_task_as_the_runs_child(runtime):
    workflow_id = await runtime.EnqueueInBodyFlow.start(subject=None)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    # A replay finds the child. It does not enqueue the task again.
    children = (
        select(func.count())
        .select_from(workflow_status)
        .where(
            column("parent_workflow_id") == workflow_id,
            column("name") == runtime.record_task.name,
        )
    )
    with runtime.schema_engine.connect() as connection:
        assert connection.scalar(children) == 1


async def test_a_scheduled_task_runs_its_body_with_no_arguments(runtime):
    SINK.clear()
    await runtime.scheduled_task._scheduled_entry(datetime.now(UTC))
    assert "task:scheduled" in SINK


async def test_a_scheduled_task_needs_a_default_for_each_parameter(runtime):
    with pytest.raises(WorkflowError, match="Give each parameter a default"):

        @task(every="0 0 1 1 *")
        async def needs_argument(target: str) -> None: ...

    @task(every="0 6 * * *")
    async def takes_a_default(target: str = "all") -> None: ...


async def test_task_name_uses_declaring_app(runtime, declared_apps):
    class Alpha(App):
        name = "alpha"
        package = "app_task_package"

    async def summarize() -> None: ...

    summarize.__module__ = "app_task_package.tasks"

    assert task(summarize).name == "alpha.summarize"


def _get_tick(kind: str) -> Callable:
    """The workflow that DBOS starts at each time of the schedule of ``kind``."""
    return _get_or_create_dbos_registry().workflow_info_map[f"{kind}.scheduled"]


async def test_scheduled_tick_fires_dispatch_not_run(runtime):
    await _get_tick("durable_sdk.scheduled_dispatch")(datetime.now(UTC))
    async with get_session(runtime.engine) as session:
        run_id = await session.scalar(
            select(Run.id).where(Run.kind == "durable_sdk.scheduled_dispatch")
        )

    run = await _wait_for_run(runtime.engine, run_id, lambda run: run.state == RunState.FINISHED)
    assert run.subject_key == "W-313131"


async def test_a_run_starts_only_as_an_account_that_can_use_the_app(runtime, monkeypatch):
    async def can_use_app(self, app):
        return False

    monkeypatch.setattr(Account, "can_use_app", can_use_app)
    tick = _get_tick("durable_sdk.daily_sweep")
    swept = SINK.count("swept")

    with pytest.raises(PermissionDenied):
        await runtime.SubjectFlow.start(subject=Widget(id=7))
    with pytest.raises(PermissionDenied):
        await tick(datetime.now(UTC))

    assert SINK.count("swept") == swept


async def test_an_ask_to_an_agent_starts_a_run_as_the_asker_who_can_use_the_app(
    runtime, monkeypatch
):
    owner_id = await _get_or_create_account_id(runtime.engine, "agent-owner@example.com")
    asker_id = await _get_or_create_account_id(runtime.engine, "agent-asker@example.com")
    outsider_id = await _get_or_create_account_id(runtime.engine, "agent-outsider@example.com")
    monkeypatch.setattr(runtime.RecordFeedback, "app", "field_notes")
    async with session_scope(runtime.engine) as session:
        agent = await Agent.create(
            session, owner=await session.get(Account, owner_id), name="Feedback recorder", **AGENT
        )
        asked = await Conversation.create(
            session, account_id=asker_id, body="Record it", agent_id=agent.id
        )
        refused = await Conversation.create(
            session, account_id=outsider_id, body="Record it", agent_id=agent.id
        )
        team = await Team.create(
            session, name="Feedback", member_ids=[asker_id], apps=["field_notes"]
        )

    # A tool call from the agent's box binds the asker and the conversation, as
    # current_account and current_conversation do for its request.
    try:
        account_token = current_account_id.set(asker_id)
        conversation_token = current_conversation_id.set(asked.id)
        try:
            with confirmed_start():
                workflow_id = await runtime.RecordFeedback.start(subject=None, repo="owner/asked")
        finally:
            current_account_id.reset(account_token)
            current_conversation_id.reset(conversation_token)
        account_token = current_account_id.set(outsider_id)
        conversation_token = current_conversation_id.set(refused.id)
        try:
            with pytest.raises(PermissionDenied):
                await runtime.RecordFeedback.start(subject=None, repo="owner/refused")
        finally:
            current_account_id.reset(account_token)
            current_conversation_id.reset(conversation_token)
    finally:
        # The runtime's database stays after this test. While a team lists field_notes, no later
        # account outside the team can use the app.
        async with session_scope(runtime.engine) as session:
            await (await Team.get(session, id=team.id)).delete()
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    async with session_scope(runtime.engine) as session:
        runs = await Run.list_for_agent(
            session,
            agent.id,
            account=await session.get(Account, asker_id),
            workflows=[runtime.RecordFeedback],
        )
    assert [(run.id, run.account_id) for run in runs] == [(workflow_id, asker_id)]


async def test_an_event_actor_account_wins_over_the_supplied_account(runtime):
    actor_id = await _get_or_create_account_id(runtime.engine, "event-actor@example.com")
    supplied_id = await _get_or_create_account_id(runtime.engine, "event-assignee@example.com")
    async with session_scope(runtime.engine) as session:
        await VaultSecret.connect(
            session,
            audience=Audience.mcp("event-provider"),
            account_id=actor_id,
            refresh_token="actor-token",
            scopes=[],
            identity={"authority": "https://github.com", "subject": "person-1"},
            identity_status=IdentityStatus.RESOLVED,
        )
    token = current_delivery.set(Delivery("github", "1", "person-1"))
    try:
        workflow_id = await runtime.RecordFeedback.start(
            subject=None, account_id=supplied_id, repo="owner/event-actor"
        )
    finally:
        current_delivery.reset(token)

    assert (await _get_run(runtime.engine, workflow_id)).account_id == actor_id


async def test_an_unknown_event_actor_cannot_use_a_listed_app(runtime, monkeypatch):
    async def exists_for_app(cls, session, app):
        return True

    supplied_id = await _get_or_create_account_id(runtime.engine, "listed-assignee@example.com")
    monkeypatch.setattr(Team, "exists_for_app", classmethod(exists_for_app))
    token = current_delivery.set(Delivery("github", "1", "nobody"))
    try:
        with pytest.raises(PermissionDenied):
            await runtime.RecordFeedback.start(
                subject=None, account_id=supplied_id, repo="owner/unknown-listed"
            )
    finally:
        current_delivery.reset(token)


async def test_an_unknown_event_actor_uses_the_supplied_account_for_an_open_app(runtime):
    supplied_id = await _get_or_create_account_id(runtime.engine, "open-assignee@example.com")
    token = current_delivery.set(Delivery("github", "1", "nobody"))
    try:
        workflow_id = await runtime.RecordFeedback.start(
            subject=None, account_id=supplied_id, repo="owner/unknown-open"
        )
    finally:
        current_delivery.reset(token)

    assert (await _get_run(runtime.engine, workflow_id)).account_id == supplied_id


async def test_a_scheduled_dispatch_needs_a_default_for_each_parameter(runtime, declared_workflows):
    with pytest.raises(WorkflowError, match="Give each parameter a default"):

        class NeedsArgument(Workflow):
            every = "0 0 1 1 *"

            async def run(self) -> None: ...

            @classmethod
            async def dispatch(cls, target: str) -> str:
                return target

    class DispatchTakesADefault(Workflow):
        every = "0 6 * * *"

        async def run(self) -> None: ...

        @classmethod
        async def dispatch(cls, target: str = "all") -> str:
            return target


async def test_apply_schedules_drops_undeclared(runtime):
    await engine.set_schedule(
        "stale_cron",
        workflow_name="durable_sdk.daily_sweep.scheduled",
        cron="0 0 1 1 *",
        timezone="UTC",
    )
    assert "stale_cron" in {schedule["schedule_name"] for schedule in DBOS.list_schedules()}

    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)

    live = {schedule["schedule_name"] for schedule in DBOS.list_schedules()}
    assert "stale_cron" not in live
    assert "durable_sdk.daily_sweep" in live


async def test_apply_schedules_resolves_operator_overrides(runtime):
    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind="durable_sdk.daily_sweep", field="schedule", value="0 0 2 1 *"
        )
    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)
    schedule = await DBOS.get_schedule_async("durable_sdk.daily_sweep")
    assert schedule["schedule"] == "0 0 2 1 *"

    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind="durable_sdk.daily_sweep", field="schedule_enabled", value=False
        )
    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)
    paused = await DBOS.get_schedule_async("durable_sdk.daily_sweep")
    assert paused["status"] == "PAUSED"
    assert paused["schedule_id"] == schedule["schedule_id"]

    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind="durable_sdk.daily_sweep", field="schedule", value="0 0 3 1 *"
        )
    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)
    retuned = await DBOS.get_schedule_async("durable_sdk.daily_sweep")
    assert retuned["status"] == "PAUSED"
    assert retuned["schedule"] == "0 0 3 1 *"
    assert retuned["schedule_id"] == schedule["schedule_id"]

    invocation = await trigger_schedule("durable_sdk.daily_sweep")
    handle = await DBOS.retrieve_workflow_async(invocation)
    await asyncio.wait_for(handle.get_result(), timeout=15)
    assert "swept" in SINK
    # No person stands behind a run of a cron.
    assert "sweep-unattended:True" in SINK
    async with get_session(runtime.engine) as session:
        swept = await Run.wait_for_end(session, invocation)
    # No start gave it an input.
    assert (swept.input, swept.result) == (None, "Two rows swept")
    # Only the workflow of a file has the rule of 'overlap'. The tick of a Python workflow
    # records no checkpoint of it.
    recorded = await DBOS.list_workflow_steps_async(invocation, load_output=False)
    assert [step["function_name"] for step in recorded] == [
        "durable_sdk.daily_sweep.can_use_app",
        "run.running",
        "durable_sdk.daily_sweep.run",
        "run.finished",
    ]
    async with session_scope(runtime.engine) as session:
        history = await session.execute(latest_invocations(["durable_sdk.daily_sweep"], limit=8))
    assert [row.run for row in history] == [invocation]
    # The read knows Run now by the id that DBOS gives to its run.
    assert (await _get_run(runtime.engine, invocation)).started_by is None
    assert (await DBOS.get_schedule_async("durable_sdk.daily_sweep"))["status"] == "PAUSED"

    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind="durable_sdk.daily_sweep", field="schedule", value=None
        )
        await SettingsOverride.set_workflow_setting(
            session, kind="durable_sdk.daily_sweep", field="schedule_enabled", value=None
        )
    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)
    restored = await DBOS.get_schedule_async("durable_sdk.daily_sweep")
    assert restored["schedule"] == "0 0 1 1 *"
    assert restored["status"] == "ACTIVE"


async def test_session_scope_commits_writes(runtime):
    async with session_scope(runtime.engine) as session:
        await SettingsOverride.write(session, "session_scope_commit_probe", {"landed": True})

    async with get_session(runtime.engine) as session:
        row = await session.get(SettingsOverride, "session_scope_commit_probe")
        assert row
        assert row.value == {"landed": True}


async def test_apply_schedules_evaluates_cron_in_installation_timezone(runtime, monkeypatch):
    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)
    assert (await DBOS.get_schedule_async("durable_sdk.daily_sweep"))["cron_timezone"] == "UTC"

    settings = engine.get_settings().model_copy(update={"timezone": "Europe/Madrid"})
    monkeypatch.setattr(engine, "get_settings", lambda: settings)
    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)
    assert (await DBOS.get_schedule_async("durable_sdk.daily_sweep"))[
        "cron_timezone"
    ] == "Europe/Madrid"
    task_schedule = await DBOS.get_schedule_async(engine._task_schedules[0][0])
    assert task_schedule["cron_timezone"] == "UTC"


async def test_user_settings_get_recreates_the_singleton(runtime):
    async with session_scope(runtime.engine):
        await db_session().execute(delete(InstallationSettings))
    async with session_scope(runtime.engine) as session:
        await InstallationSettings.get_or_create(session)
    async with session_scope(runtime.engine) as session:
        assert await session.get(InstallationSettings, 1)


async def test_a_run_hydrates_the_subject_row_it_was_started_for(runtime):
    async with session_scope(runtime.engine):
        widget = Widget()
        db_session().add(widget)
        await db_session().flush()
        assert widget.identity == {"app": "durable_sdk", "type": "widget", "id": widget.id}

        run = runtime.SubjectFlow()
        run._subject = widget.identity

        assert await run.subject is widget


async def test_input_is_validated_at_start(runtime):
    with pytest.raises(ValidationError):
        await runtime.SampleFlow.start(subject=Widget(id=333333), repo=1)
    with pytest.raises(WorkflowError):
        await runtime.SubjectFlow.start(subject=Widget(id=333333), repo="x")

    workflow_id = await runtime.RecordFeedback.start(subject=None, repo="owner/flat")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert "owner/flat" in SINK


async def test_start_holds_a_run_to_the_declared_subject(runtime):
    with pytest.raises(WorkflowError, match="is about Widget, not Gadget"):
        await runtime.SubjectFlow.start(subject=Gadget(id="g1"))
    with pytest.raises(WorkflowError, match="is about Widget, not nothing"):
        await runtime.SubjectFlow.start(subject=None)
    with pytest.raises(WorkflowError, match="declares no subject"):
        await runtime.ReviewFlow.start(subject=Widget(id=999999))


async def test_run_signature_is_enforced(runtime):
    with pytest.raises(WorkflowError):

        class UntypedFlow(Workflow):
            async def run(self, repo) -> None: ...

    with pytest.raises(WorkflowError):

        class SplatFlow(Workflow):
            async def run(self, **kwargs: str) -> None: ...

    with pytest.raises(WorkflowError):

        class UntypedMultistepFlow(Workflow):
            async def run_multistep(self, repo) -> None: ...


class Opaque:
    """A value that JSON cannot hold."""


class Shape(Protocol):
    def get_area(self) -> float: ...


@dataclass
class Outcome:
    text: str
    raw: Opaque | None = None


class Ending:
    """A value that JSON cannot hold, and the base of one that it can."""


@dataclass
class GoodEnding(Ending):
    text: str


class Title(str):
    pass


Answer = TypeVar("Answer")


@pytest.mark.parametrize("returned", [Widget, Opaque, Widget | Opaque], ids=str)
async def test_a_workflow_that_returns_a_type_with_no_json_is_refused(runtime, returned):
    with pytest.raises(WorkflowError, match="Return None, a model, or a JSON value"):

        class OpaqueFlow(Workflow):
            async def run(self) -> returned: ...


# A refusal stops the load of the app, so the check leaves each of these to the run.
@pytest.mark.parametrize(
    "returned",
    [
        None,
        Decision | None,
        dict[str, datetime],
        Title,
        object,
        Any,
        Answer,
        NoReturn,
        Never,
        Widget | None,
        list[Widget],
        Shape,
        Outcome,
        Ending,
        "TypeOnlyImport",
        "asyncio.NoSuchName",
        "list[",
    ],
    ids=str,
)
async def test_a_workflow_that_can_return_json_is_accepted(runtime, declared_workflows, returned):
    class ReadableFlow(Workflow):
        async def run(self) -> returned: ...

    assert ReadableFlow.kind == "durable_sdk.readable_flow"


async def test_a_workflow_declares_exactly_one_body(runtime):
    with pytest.raises(WorkflowError, match="A workflow defines exactly one of the two"):

        class BothFlow(Workflow):
            async def run(self) -> None: ...
            async def run_multistep(self) -> None: ...

    with pytest.raises(WorkflowError, match="defines neither run"):

        class NeitherFlow(Workflow):
            async def other(self) -> None: ...


async def test_step_on_run_or_run_multistep_is_rejected(runtime):
    with pytest.raises(WorkflowError, match="does not take @step"):

        class StepOnRunFlow(Workflow):
            @step
            async def run(self) -> None: ...

    with pytest.raises(WorkflowError, match="must not be @step"):

        class StepOnMultistepFlow(Workflow):
            @step
            async def run_multistep(self) -> None: ...


async def test_subject_reaches_body_and_result_rides_finished_event(runtime):
    workflow_id = await runtime.SubjectFlow.start(subject=Widget(id=7))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    assert "subj-id:7" in SINK

    async with get_session(runtime.engine) as session:
        finished = (
            await session.execute(
                select(Event).where(
                    Event.type == "workflow.finished",
                    Event.subject_id == "7",
                    Event.payload["run"].astext == workflow_id,
                )
            )
        ).scalar_one()

    assert finished.payload["result"] == {"action": "ok"}
    assert await DBOS.get_result_async(workflow_id) == Decision(action="ok")


async def test_registry_rejects_duplicate_key(runtime):
    capabilities = Registry("test", key=lambda entry: entry["kind"])
    capability = {"kind": "k"}
    capabilities.register(capability)
    capabilities.register(capability)
    with pytest.raises(ValueError, match="durable identity"):
        capabilities.register({"kind": "k"})


async def test_run_events_carry_subject(runtime):
    workflow_id = await runtime.SubjectFlow.start(subject=Widget(id=4242))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    async with get_session(runtime.engine) as session:
        events = list(
            await session.scalars(select(Event).where(Event.payload["run"].astext == workflow_id))
        )

    assert sorted(event.type for event in events) == ["workflow.finished", "workflow.scheduled"]
    assert {event.subject_type for event in events} == {"widget"}
    assert {event.subject_id for event in events} == {"4242"}
    assert {event.subject_key for event in events} == {"W-4242"}


async def test_a_start_after_the_run_ends_starts_a_fresh_run(runtime):
    subject = Widget(id=515151)
    workflow_id = await runtime.SampleFlow.start(subject=subject, repo="owner/app")
    parked = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state == RunState.PARKED
    )
    await parked.resume(action="merge")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    deadline = asyncio.get_event_loop().time() + 10.0
    fresh = workflow_id
    while fresh == workflow_id and asyncio.get_event_loop().time() < deadline:
        fresh = await runtime.SampleFlow.start(subject=subject, repo="owner/app")
        if fresh == workflow_id:
            await asyncio.sleep(0.1)
    assert fresh != workflow_id


async def test_failed_enqueue_claims_no_slot(runtime, monkeypatch):
    subject = Widget(id=424242)

    async def enqueue_unavailable(*args, **kwargs):
        raise RuntimeError("queue down")

    with monkeypatch.context() as patched:
        patched.setattr("druks.workflows.enqueue_in_transaction", enqueue_unavailable)
        with pytest.raises(RuntimeError, match="queue down"):
            await runtime.SubjectFlow.start(subject=subject)

    workflow_id = await runtime.SubjectFlow.start(subject=subject)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)


async def test_subjectless_run_emits_no_events(runtime):
    workflow_id = await runtime.RecordFeedback.start(subject=None, repo="owner/quiet")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    async with get_session(runtime.engine) as session:
        events = list(
            await session.scalars(select(Event).where(Event.payload["run"].astext == workflow_id))
        )

    assert not events


async def test_announcements_survive_subscriber_retry_and_workflow_replay(runtime):
    deliveries = []

    @subscribe("test.revision", workflow=runtime.AnnounceFlow)
    async def receive(*, subject: Widget, revision: int) -> None:
        async with get_session(runtime.engine) as session:
            events = list(await session.scalars(select(Event).filter_by(type="test.revision")))
        deliveries.append((revision, len(events)))
        if len(deliveries) == 1:
            raise RuntimeError("Subscriber unavailable")

    workflow_id = await runtime.AnnounceFlow.start(subject=Widget(id=7))
    marker = f"announced:{workflow_id}"
    try:
        await _wait_for_run(runtime.engine, workflow_id, lambda run: SINK.count(marker) == 1)
        assert deliveries == [(1, 1), (1, 1), (2, 2)]

        await DBOS.resume_workflow_async(workflow_id)
        await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
        assert SINK.count(marker) == 2

        async with get_session(runtime.engine) as session:
            events = list(
                await session.scalars(
                    select(Event).filter_by(type="test.revision").order_by(Event.id)
                )
            )
        assert [event.payload for event in events] == [
            {"revision": 1, "run": workflow_id, "kind": runtime.AnnounceFlow.kind},
            {"revision": 2, "run": workflow_id, "kind": runtime.AnnounceFlow.kind},
        ]
        assert deliveries == [(1, 1), (1, 1), (2, 2)]
    finally:
        await DBOS.cancel_workflow_async(workflow_id)


async def test_replace_starts_a_new_run_in_place_of_the_active_run(runtime):
    subject = Widget(id=818181)
    first = await runtime.DoubleGateFlow.start(subject=subject)
    try:
        await _wait_for_run(runtime.engine, first, lambda run: run.state == RunState.PARKED)

        parent = await runtime.ReplacingFlow.start(subject=None)

        await _wait_for_run(runtime.engine, parent, lambda run: run.state == RunState.FINISHED)
        cancelled = await _wait_for_run(
            runtime.engine, first, lambda run: run.state == RunState.CANCELLED
        )
        assert cancelled.failure == REPLACED_FAILURE
        # The gate of the new run can write to SINK before this line reads it.
        replaced = next(entry for entry in reversed(SINK) if entry.startswith("replaced:"))
        second = replaced.removeprefix("replaced:")
        await _wait_for_run(runtime.engine, second, lambda run: run.state == RunState.PARKED)

        # A replay of the body returns the new run, and leaves it running.
        steps = await DBOS.list_workflow_steps_async(parent)
        replay = await DBOS.fork_workflow_async(parent, steps[-1]["function_id"] + 1)
        await replay.get_result()
        assert SINK[-1] == replaced
        assert (await _get_run(runtime.engine, second)).state == RunState.PARKED
    finally:
        await runtime.DoubleGateFlow.cancel(subject)


async def test_replace_reports_the_cancel_to_the_chat_that_started_the_old_run(runtime):
    subject = Widget(id=818181)
    first = await runtime.DoubleGateFlow.start(subject=subject)
    try:
        await _wait_for_run(runtime.engine, first, lambda run: run.state == RunState.PARKED)
        account_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
        async with get_session(runtime.engine) as session:
            conversation = await Conversation.create(
                session, account_id=account_id, body="Check the widget"
            )
            (await session.get(Run, first)).conversation_id = conversation.id
            await session.commit()

        parent = await runtime.ReplacingFlow.start(subject=None)

        await _wait_for_run(runtime.engine, parent, lambda run: run.state == RunState.FINISHED)
        deadline = asyncio.get_event_loop().time() + 15
        while asyncio.get_event_loop().time() < deadline:
            async with get_session(runtime.engine) as session:
                reports = await session.scalars(
                    select(Message.body).where(
                        Message.conversation_id == conversation.id, Message.is_internal
                    )
                )
                report = reports.first()
            if report:
                break
            await asyncio.sleep(0.1)
        assert report == CANCELLED_MESSAGE.format(run=first, reason=REPLACED_FAILURE)
    finally:
        await runtime.DoubleGateFlow.cancel(subject)


async def test_replace_refuses_outside_a_workflow_body(runtime):
    with pytest.raises(WorkflowError, match="workflow body"):
        await runtime.DoubleGateFlow.replace(subject=Widget(id=818182))


async def test_admission_waits_for_the_commit_and_deduplicates(runtime, declared_workflows):
    class AdmissionFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await DBOS.recv_async("finish")

    subject = Widget(id=750750)
    scheduled = select(Event).filter_by(type="workflow.scheduled", subject_id="750750")
    workflow_id = ""
    try:
        async with session_scope(runtime.engine) as session:
            await session.execute(select(Widget).where(Widget.id == 750750))
            workflow_id = await AdmissionFlow.start(subject=subject)
            assert await AdmissionFlow.start(subject=subject) == workflow_id
            assert db_session() is session
            assert session.in_transaction()

            async with get_session(runtime.engine) as reader:
                assert not list(await reader.scalars(scheduled))

        async with get_session(runtime.engine) as reader:
            events = list(await reader.scalars(scheduled))
        assert len(events) == 1
        assert events[0].payload == {"run": workflow_id, "kind": AdmissionFlow.kind}
        assert events[0].subject_key == "W-750750"
    finally:
        if workflow_id:
            await DBOS.send_async(workflow_id, "done", topic="finish")
            await _wait_for_run(
                runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED
            )


async def test_a_concurrent_start_of_a_held_subject_returns_the_live_run(
    runtime, declared_workflows
):
    class HeldFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await DBOS.recv_async("finish")

    subject = Widget(id=760760)

    async def start_in_another_transaction() -> str:
        async with session_scope(runtime.engine):
            run_id = await HeldFlow.start(subject=subject)
            # The collision left the transaction usable.
            await db_session().execute(select(1))
            return run_id

    workflow_id = ""
    try:
        async with session_scope(runtime.engine):
            workflow_id = await HeldFlow.start(subject=subject)
            second = asyncio.create_task(start_in_another_transaction())
            # The second start waits until this transaction commits. The two thus overlap.
            await asyncio.sleep(0.5)
            assert not second.done()
        assert await second == workflow_id
    finally:
        if workflow_id:
            await DBOS.send_async(workflow_id, "done", topic="finish")
            await _wait_for_run(
                runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED
            )


async def test_a_slot_freed_before_the_holder_read_is_claimed(runtime, monkeypatch):
    enqueue = DBOSClient.enqueue_in_transaction
    calls = []

    def collide_once(self, connection_or_session, options, *args):
        if options["workflow_name"] == constants.DELIVER_SIGNAL_WORKFLOW:
            return enqueue(self, connection_or_session, options, *args)
        calls.append(options["workflow_id"])
        if len(calls) == 1:
            # A holder that ended between the collision and the read leaves the slot free.
            raise DBOSQueueDeduplicatedError(
                options["workflow_id"], options["queue_name"], options["deduplication_id"]
            )
        return enqueue(self, connection_or_session, options, *args)

    monkeypatch.setattr(DBOSClient, "enqueue_in_transaction", collide_once)
    async with session_scope(runtime.engine):
        widget = await Widget.create(id=781781)
        workflow_id = await runtime.SubjectFlow.start(subject=widget)

    assert calls == [workflow_id, workflow_id]
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)


async def test_retry_reruns_the_step_whose_result_the_body_refused(runtime, declared_workflows):
    calls = []

    class RefusedDelivery(Workflow):
        subject = Widget

        @step
        async def plan(self) -> None:
            calls.append("plan")

        @step
        async def deliver(self) -> str:
            calls.append("deliver")
            return "refused"

        async def run_multistep(self) -> None:
            await self.plan()
            if await self.deliver() == "refused":
                raise FatalError("delivery refused")

    first_id = await RefusedDelivery.start(subject=Widget(id=8))
    await _wait_for_run(runtime.engine, first_id, lambda run: run.state == RunState.FAILED)
    async with session_scope(runtime.engine) as session:
        first_run = await session.get(Run, first_id)
        retry_id = await first_run.retry()
    await _wait_for_run(runtime.engine, retry_id, lambda run: run.state == RunState.FAILED)

    assert calls == ["plan", "deliver", "deliver"]
    async with get_session(runtime.engine) as reader:
        retried = await reader.get(Run, retry_id)
    assert retried.failure == "delivery refused"


async def test_retry_replays_a_failed_attempt_that_a_later_step_moved_past(
    runtime, declared_workflows
):
    calls = []

    class RetriedWork(Workflow):
        subject = Widget

        @step
        async def implement(self) -> None:
            calls.append("implement")
            if calls.count("implement") == 1:
                raise RuntimeError("first attempt")

        @step
        async def nudge(self) -> None:
            calls.append("nudge")

        async def run_multistep(self) -> None:
            try:
                await self.implement()
            except RuntimeError:
                await self.implement()
            await self.nudge()
            raise FatalError("review wait failed")

    first_id = await RetriedWork.start(subject=Widget(id=9))
    await _wait_for_run(runtime.engine, first_id, lambda run: run.state == RunState.FAILED)
    async with session_scope(runtime.engine) as session:
        first_run = await session.get(Run, first_id)
        retry_id = await first_run.retry()
    await _wait_for_run(runtime.engine, retry_id, lambda run: run.state == RunState.FAILED)

    assert calls == ["implement", "implement", "nudge", "nudge"]


async def test_retry_reruns_a_failed_step_that_a_later_step_followed(runtime, declared_workflows):
    calls = []

    class LimitedWork(Workflow):
        subject = Widget

        @step
        async def call(self) -> None:
            calls.append("call")
            raise RuntimeError("usage limit")

        @step
        async def wait(self) -> None:
            calls.append("wait")

        async def run_multistep(self) -> None:
            try:
                await self.call()
            except RuntimeError:
                await self.wait()
                raise

    first_id = await LimitedWork.start(subject=Widget(id=10))
    await _wait_for_run(runtime.engine, first_id, lambda run: run.state == RunState.FAILED)
    async with session_scope(runtime.engine) as session:
        first_run = await session.get(Run, first_id)
        retry_id = await first_run.retry()
    await _wait_for_run(runtime.engine, retry_id, lambda run: run.state == RunState.FAILED)

    assert calls == ["call", "wait", "call", "wait"]


async def test_failed_retry_attempts_keep_separate_terminal_records(runtime, declared_workflows):
    class FailingAttempt(Workflow):
        subject = Widget

        async def run(self) -> None:
            raise FatalError("Source unavailable")

    first_id = await FailingAttempt.start(subject=Widget(id=7))
    await _wait_for_run(runtime.engine, first_id, lambda run: run.state == RunState.FAILED)
    async with session_scope(runtime.engine) as session:
        first_run = await session.get(Run, first_id)
        retry_id = await first_run.retry()
    await _wait_for_run(runtime.engine, retry_id, lambda run: run.state == RunState.FAILED)

    assert retry_id != first_id
    async with get_session(runtime.engine) as reader:
        retried = await reader.get(Run, retry_id)
        events = list(await reader.scalars(select(Event).filter_by(type="workflow.failed")))
    assert retried.retry_from == first_id
    failures = [event for event in events if event.payload["run"] in {first_id, retry_id}]
    assert len(failures) == 2
    assert {event.payload["run"] for event in failures} == {first_id, retry_id}
    assert {event.payload["failure"] for event in failures} == {"Source unavailable"}


@pytest.mark.parametrize("body", ["run", "run_multistep"])
async def test_a_read_on_the_box_holds_no_connection(
    runtime, monkeypatch, declared_workflows, body
):
    # The agent can be a step of its own, or run inside the body's step. Either way, a
    # read in prepare() commits on its own. The box thus holds no connection through
    # the run.
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({"action": "go"}, seen=[], held=[]),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    seen: list[tuple[bool, bool]] = []

    class ReadingWorkspace(Workspace):
        async def prepare(self) -> None:
            widget = await db_session().scalar(select(Widget).where(Widget.id == 7))
            seen.append((bool(widget), _holds_a_connection()))

    async def call_the_agent(self) -> None:
        await runtime.AgentFlow.DECIDER(body="x")

    ReadingFlow = type(
        "ReadingFlow",
        (Workflow,),
        {"subject": Widget, "workspace_class": ReadingWorkspace, body: call_the_agent},
    )

    workflow_id = await ReadingFlow.start(subject=Widget(id=7))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert seen == [(True, False)]


async def test_a_step_holds_no_connection_between_operations(runtime, declared_workflows):
    held: list[bool] = []

    class ProbeFlow(Workflow):
        subject = Widget

        @step
        async def read_the_widget(self) -> None:
            await Widget.get(id=7)
            held.append(_holds_a_connection())

        async def run_multistep(self) -> None:
            await self.read_the_widget()

    workflow_id = await ProbeFlow.start(subject=Widget(id=7))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert held == [False]


async def test_writes_in_an_atomic_block_commit_together_or_not_at_all(runtime, declared_workflows):
    class AtomicFlow(Workflow):
        subject = Widget

        @step
        async def write_and_fail(self) -> None:
            await Widget.create(id=7201)
            with contextlib.suppress(ValueError):
                async with atomic():
                    await Widget.create(id=7202)
                    raise ValueError("abandoned")

        async def run_multistep(self) -> None:
            await self.write_and_fail()

    workflow_id = await AtomicFlow.start(subject=Widget(id=7))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    async with get_session(runtime.engine) as session:
        ids = set(await session.scalars(select(Widget.id).where(Widget.id.in_((7201, 7202)))))
    assert ids == {7201}


async def test_the_prompt_override_lookup_reads_in_the_call_session(runtime, monkeypatch):
    # The lookup reads the GitHub credential from a row.
    seen: list[dict] = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({"action": "go"}, seen=seen, held=[]),
    )

    async def resolve_override(*_args, **_kwargs):
        await db_session().scalar(select(Account))
        return "TUNED {{ body }}"

    monkeypatch.setattr("druks.prompts.resolver._resolve_override", resolve_override)

    workflow_id = await runtime.AgentFlow.start(subject=None, repo="owner/app")
    run = await _wait_for_run(
        runtime.engine, workflow_id, lambda run: run.state in (RunState.FINISHED, RunState.FAILED)
    )

    assert not run.failure
    assert seen[0]["prompt"] == "TUNED x"


@pytest.mark.usefixtures("tmp_data_dir")
async def test_output_event_survives_completed_step_replay(
    runtime, monkeypatch, declared_workflows
):
    calls = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({"action": "reviewed"}, seen=calls, held=[]),
    )
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    completed = []

    class OutputFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            for _ in range(2):
                await runtime.AgentFlow.DECIDER(contract=ReviewResult, body="x")
            completed.append(self.workflow_id)
            if len(completed) == 1:
                raise asyncio.CancelledError

    workflow_id = await OutputFlow.start(subject=Widget(id=7))
    await _wait_for_run(runtime.engine, workflow_id, lambda run: len(completed) == 1)
    await DBOS.resume_workflow_async(workflow_id)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)
    assert len(completed) == 2
    assert len(calls) == 2
    async with get_session(runtime.engine) as session:
        events = list(
            await session.scalars(
                select(Event).where(
                    Event.type == "review.completed", Event.payload["run"].astext == workflow_id
                )
            )
        )
        artifacts = list(
            await session.scalars(
                select(Artifact).join(AgentCall).where(AgentCall.run_id == workflow_id)
            )
        )
    assert len(events) == len(artifacts) == 2
    assert {event.payload["artifact_id"] for event in events} == {
        artifact.id for artifact in artifacts
    }
    assert {event.payload["agent_call_id"] for event in events} == {
        call["call_id"] for call in calls
    }


@pytest.mark.usefixtures("tmp_data_dir")
async def test_field_notes_activity_through_admission_review_failure_and_replay(
    runtime, monkeypatch
):
    calls = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({"gist": "The pump overheated."}, seen=calls, held=[]),
    )
    monkeypatch.setattr("druks.workflows.get_template_id", AsyncMock(return_value="template-test"))
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    completed = []
    body = Summarize.run_multistep

    async def interrupt_after_approval(self):
        await body(self)
        completed.append(self.workflow_id)
        if len(completed) == 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(Summarize, "run_multistep", interrupt_after_approval)
    async with session_scope(runtime.engine):
        approved_note = await Note.create(body="The pump ran hot.")
        failed_note = await Note.create(body="The reading is unclear.")

    approved_id = await Summarize.dispatch(note=approved_note)
    await _wait_for_run(runtime.engine, approved_id, lambda run: run.is_parked)
    async with session_scope(runtime.engine):
        await OperatorReply.answer(
            approved_note,
            workflow=Summarize,
            action="request_changes",
            note="Name the pump.",
        )
    await _wait_for_run(runtime.engine, approved_id, lambda run: len(calls) == 2 and run.is_parked)
    async with session_scope(runtime.engine):
        await OperatorReply.answer(approved_note, workflow=Summarize, action="approve")
    await _wait_for_run(runtime.engine, approved_id, lambda run: len(completed) == 1)
    await DBOS.resume_workflow_async(approved_id)
    await _wait_for_run(runtime.engine, approved_id, lambda run: run.state == RunState.FINISHED)

    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _fake_ephemeral_returning({}, seen=calls, held=[]),
    )
    failed_id = await Summarize.dispatch(note=failed_note)
    await _wait_for_run(runtime.engine, failed_id, lambda run: run.state == RunState.FAILED)

    assert completed == [approved_id, approved_id]
    async with session_scope(runtime.engine) as session:
        assert (await Note.get(id=approved_note.id)).gist == "The pump overheated."
        catalog = await Catalog.current(session)
        activity = list(
            await db_session().scalars(
                Event.get_history(
                    apps=catalog.apps.values(), account=None, catalog=catalog, app="field_notes"
                ).order_by(Event.id)
            )
        )
    approved_event_types = [
        event.type for event in activity if event.payload.get("run") == approved_id
    ]
    failed_event_types = [event.type for event in activity if event.payload.get("run") == failed_id]
    review_round = ["gist.prepared", "workflow.parked", "workflow.running"]
    assert approved_event_types == [
        "workflow.scheduled",
        *review_round,
        *review_round,
        "note.gist_approved",
        "workflow.finished",
    ]
    assert failed_event_types == ["workflow.scheduled", "workflow.failed"]


def _get_spans(runtime, workflow_id: str) -> list[ReadableSpan]:
    """What the process exports for a run: each span of the trace of each execution, and
    the trace of a wait that a cancel ends."""
    spans = runtime.read_spans()
    traces = {
        span.context.trace_id
        for span in spans
        if workflow_id
        in (span.attributes.get("druks.run_id"), span.attributes.get("dbos.operation.workflow_id"))
    }
    return [span for span in spans if span.context.trace_id in traces]


@pytest.mark.parametrize(
    ("declaration", "subject", "subject_attributes", "is_recovered"),
    [
        (
            {"subject": Widget},
            Widget(id=4242),
            {
                "druks.subject_app": "durable_sdk",
                "druks.subject_type": "widget",
                "druks.subject_id": "4242",
            },
            False,
        ),
        ({}, None, {}, False),
        (
            {"subject": Widget},
            Widget(id=4242),
            {
                "druks.subject_app": "durable_sdk",
                "druks.subject_type": "widget",
                "druks.subject_id": "4242",
            },
            True,
        ),
    ],
    ids=["subject", "subjectless", "recovered"],
)
async def test_each_execution_of_a_run_spans_its_run_and_its_steps(
    runtime, declared_workflows, declaration, subject, subject_attributes, is_recovered
):
    executions: list[str] = []

    async def plan(self) -> None: ...

    async def deliver(self) -> None: ...

    async def run_multistep(self) -> None:
        await self.plan()
        await self.deliver()
        executions.append(self.workflow_id)
        if is_recovered and len(executions) == 1:
            # The process stops after the steps. Recovery thus runs the body again.
            raise asyncio.CancelledError

    TwoStepFlow = type(
        "TwoStepFlow",
        (Workflow,),
        {
            **declaration,
            "plan": step(plan),
            "deliver": step(deliver),
            "run_multistep": run_multistep,
        },
    )
    workflow_id = await TwoStepFlow.start(subject=subject)
    if is_recovered:
        await _wait_for_run(runtime.engine, workflow_id, lambda run: executions)
        await DBOS.resume_workflow_async(workflow_id)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    spans = _get_spans(runtime, workflow_id)
    kind = TwoStepFlow.kind
    runs = [span for span in spans if span.name == kind]
    assert len(runs) == len(executions)
    for run in runs:
        attributes = {
            key: run.attributes[key] for key in run.attributes if key.startswith("druks.")
        }
        assert attributes == {
            "druks.app": TwoStepFlow.app,
            "druks.run_id": workflow_id,
            **subject_attributes,
        }
        steps = sorted(
            (
                span
                for span in spans
                if span.name.startswith(f"{kind}.") and span.parent.span_id == run.context.span_id
            ),
            key=attrgetter("start_time"),
        )
        assert [span.name for span in steps] == [f"{kind}.plan", f"{kind}.deliver"]


@pytest.mark.parametrize(
    ("is_recovered", "ttl_seconds", "end", "status"),
    [
        (
            False,
            GATE_TTL_SECONDS,
            lambda flow, subject, run: run.resume(action="go"),
            StatusCode.UNSET,
        ),
        (
            True,
            GATE_TTL_SECONDS,
            lambda flow, subject, run: run.resume(action="go"),
            StatusCode.UNSET,
        ),
        (False, 1, lambda flow, subject, run: asyncio.sleep(0), StatusCode.ERROR),
        (
            False,
            GATE_TTL_SECONDS,
            lambda flow, subject, run: flow.cancel(subject),
            StatusCode.ERROR,
        ),
    ],
    ids=["answered", "recovered", "timed-out", "cancelled"],
)
async def test_a_gate_wait_spans_from_the_recorded_park_to_its_end(
    runtime, monkeypatch, declared_workflows, is_recovered, ttl_seconds, end, status
):
    class Hold(Gate):
        name = "hold"
        action: str = ""

    class HoldFlow(Workflow):
        subject = Widget

        async def run_multistep(self) -> None:
            await Hold.wait(ttl_seconds=ttl_seconds)

    subject = Widget(id=919191)
    receive = DBOS.recv_async
    stops: list[str] = []

    async def stop_at_the_gate_once(topic, timeout_seconds):
        if is_recovered and not stops:
            stops.append(topic)
            # The process stops while the run waits at its gate.
            raise asyncio.CancelledError
        return await receive(topic, timeout_seconds=timeout_seconds)

    monkeypatch.setattr("druks.durable.engine.recv", stop_at_the_gate_once)
    workflow_id = await HoldFlow.start(subject=subject)
    if is_recovered:
        await _wait_for_run(runtime.engine, workflow_id, lambda run: stops)
        await DBOS.resume_workflow_async(workflow_id)
    parked = await _wait_for_run(runtime.engine, workflow_id, lambda run: run.input_requested_at)
    # A person needs some time to answer.
    await asyncio.sleep(0.2)
    await end(HoldFlow, subject, parked)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: not run.is_active)

    [wait] = [span for span in _get_spans(runtime, workflow_id) if span.name == "gate_wait hold"]
    assert dict(wait.attributes) == {"druks.gate": "hold", "druks.run_id": workflow_id}
    assert wait.start_time == int(parked.input_requested_at.timestamp() * 1_000_000_000)
    assert wait.end_time - wait.start_time > 200_000_000
    assert wait.status.status_code is status


@pytest.mark.parametrize(
    ("flow_name", "step_name", "outcome", "usage", "exception_types"),
    [
        (
            "AgentBodyFlow",
            f"agent.{DurableSdk.decider.id}",
            make_agent_result(
                {"action": "ship"}, agent=DurableSdk.decider.id, cost_usd=0.42, cost_metadata=USAGE
            ),
            USAGE_ATTRIBUTES,
            [],
        ),
        (
            "AgentFlow",
            "run",
            make_agent_result(
                {"action": "ship"}, agent=DurableSdk.decider.id, cost_usd=0.42, cost_metadata=USAGE
            ),
            USAGE_ATTRIBUTES,
            [],
        ),
        (
            "AgentBodyFlow",
            f"agent.{DurableSdk.decider.id}",
            HarnessTimeoutError("the box answered https://box.example/v1?token=secret-token"),
            {},
            ["druks.harnesses.exceptions.HarnessTimeoutError"],
        ),
        (
            "AgentFlow",
            "run",
            make_agent_result({"action": "ship"}, agent=DurableSdk.decider.id),
            {},
            [],
        ),
    ],
    ids=["top-level", "inside-step", "failed", "no-usage"],
)
async def test_an_agent_call_spans_under_its_run_with_the_usage_it_reports(
    runtime, monkeypatch, flow_name, step_name, outcome, usage, exception_types
):
    @contextlib.asynccontextmanager
    async def ephemeral(self, **_kwargs):
        yield SimpleNamespace(run_agent=AsyncMock(side_effect=[outcome]), id="host-test")

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)
    monkeypatch.setattr("druks.workflows.get_template", _fake_template)
    flow = getattr(runtime, flow_name)
    workflow_id = await flow.start(subject=None, repo="owner/app")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: not run.is_active)

    async with get_session(runtime.engine) as session:
        [recorded] = await AgentCall.list_for_run(session, workflow_id)
    spans = _get_spans(runtime, workflow_id)
    [run] = [span for span in spans if span.name == flow.kind]
    [call] = [span for span in spans if span.name == f"agent_call {DurableSdk.decider.id}"]
    [call_step] = [span for span in spans if span.context.span_id == call.parent.span_id]
    assert call_step.name == f"{flow.kind}.{step_name}"
    assert call_step.parent.span_id == run.context.span_id
    assert dict(call.attributes) == {
        "druks.agent": DurableSdk.decider.id,
        "druks.run_id": workflow_id,
        "druks.harness": "claude",
        "druks.model": recorded.model,
        **usage,
    }
    # The process exports a failure as the type of its exception, never as its text.
    for span in (run, call):
        assert [event.attributes["exception.type"] for event in span.events] == exception_types
        assert not span.status.description
    assert run.attributes.get("druks.failure_code") == ("timeout" if exception_types else None)


async def test_a_run_keeps_its_trace_under_a_request_that_sends_none(runtime):
    # The span of a request whose caller sampled none of its trace.
    caller = trace.SpanContext(uuid4().int, 1, is_remote=False)
    with trace.use_span(trace.NonRecordingSpan(caller)):
        workflow_id = await runtime.RecordFeedback.start(subject=None, repo="owner/unsampled")
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.FINISHED)

    exported = {span.name for span in _get_spans(runtime, workflow_id)}
    assert exported >= {"durable_sdk.record_feedback", "durable_sdk.record_feedback.note_repo"}


async def _make_schedule(runtime, *, agent_id: str | None = None) -> Schedule:
    async with get_session(runtime.engine) as session:
        account = await Account.get_or_create(session, "op@example.com")
        conversation = await Conversation.create(
            session, account_id=account.id, body="Scan payments every 2 hours", agent_id=agent_id
        )
        schedule = await Schedule.create(
            session,
            account=account,
            agent_id=agent_id,
            conversation_id=conversation.id,
            tool="field_notes_scan",
            arguments={"repo": "payments"},
            cron="0 */2 * * *",
            tool_names=["field_notes_scan"],
        )
        await session.commit()
        return schedule


async def test_a_due_time_whose_tool_refuses_the_call_fails_and_is_told_in_the_chat(
    runtime, monkeypatch
):
    schedule = await _make_schedule(runtime)
    items = [{"repo": "acme/api"}, {"repo": "acme/web"}]
    async with session_scope(runtime.engine) as session:
        saved = await session.get(Schedule, schedule.id)
        saved.for_each = items
    called = []

    async def call_tool(schedule_id, item):
        called.append((schedule_id, item))
        if item == items[0]:
            raise ScheduleSkipped("Access denied.")

    monkeypatch.setattr("druks.schedules.service.call_tool", call_tool)

    with pytest.raises(ScheduleSkipped, match="Access denied"):
        await run_schedule(datetime.now(UTC), {"schedule_id": schedule.id})

    assert called == [(schedule.id, item) for item in items]
    async with get_session(runtime.engine) as session:
        notes = list(
            await session.scalars(
                select(Message.body).where(
                    Message.conversation_id == schedule.conversation_id, Message.is_internal
                )
            )
        )
    assert notes == [
        SKIPPED_MESSAGE.format(
            tool="field_notes_scan", reason='{"repo": "acme/api"}: Access denied.'
        )
    ]
    deliveries = await DBOS.list_workflows_async(name="chat.deliver")
    assert [each.input["args"] for each in deliveries].count((schedule.conversation_id,)) == 1


@pytest.mark.parametrize(
    ("tool", "cron", "refusal"),
    [
        ("field_notes_scna", "0 9 * * *", "No tool is named 'field_notes_scna'"),
        # DBOS reads a sixth field as seconds at the start.
        ("field_notes_scan", "0 */2 * * * 0", "is not a cron"),
        ("field_notes_scan", "0 9 30 2 *", "never comes due"),
    ],
    ids=["unknown-tool", "six-fields", "never-due"],
)
async def test_a_schedule_needs_a_known_tool_and_a_five_field_cron_that_comes_due(
    tool, cron, refusal
):
    with pytest.raises(exceptions.ValidationError, match=refusal):
        await Schedule.create(
            SimpleNamespace(),
            account=Account(username="ana"),
            agent_id=None,
            conversation_id="c",
            tool=tool,
            arguments={},
            cron=cron,
            tool_names=["field_notes_scan"],
        )


async def test_a_persons_schedule_runs_in_the_timezone_of_their_account(runtime):
    api = FastAPI(dependencies=[Depends(request_session)])
    api.include_router(schedules_router, dependencies=[Depends(current_conversation)])
    api.include_router(settings_router)
    # The MCP surface names the tools that a schedule can call.
    create_mcp_app(api)
    owner_id = await _get_or_create_account_id(runtime.engine, "traveler@example.com")
    async with get_session(runtime.engine) as session:
        chat = await Conversation.create(session, account_id=owner_id, body="A joke at 9am")
        _, token = await PersonalAccessToken.create(session, account_id=owner_id, name="t")
        await session.commit()
    owner = {"Authorization": f"Bearer {token}", CONVERSATION_HEADER: chat.id}
    daily = {"tool": "list_schedules", "arguments": {}, "cron": "0 9 * * *"}

    async with asgi_client(api) as client:
        await client.patch(
            "/api/settings/personal", json={"timezone": "Asia/Kolkata"}, headers=owner
        )
        with confirmed_start():
            made = await client.post("/api/schedules", json=daily, headers=owner)
        name = f"schedule:{made.json()['id']}"
        made_in_dbos = await DBOS.get_schedule_async(name)
        async with session_scope(runtime.engine) as session:
            reminder = Reminder.create(
                session, chat, await session.get(Account, owner_id), body="Joke", cron="0 9 * * *"
            )
        await client.patch(
            "/api/settings/personal", json={"timezone": "Europe/Madrid"}, headers=owner
        )
        moved_in_dbos = await DBOS.get_schedule_async(name)
        async with session_scope(runtime.engine) as session:
            moved_reminder = await session.get(Reminder, reminder.id)
            reminder_sends_at = moved_reminder.local_next_send_at
            await session.delete(moved_reminder)
            account = await session.get(Account, owner_id)
            await account.update_preferences(timezone="America/Lima")
            await apply_schedules(session)
        moved_at_launch = await DBOS.get_schedule_async(name)
        await client.delete(f"/api/schedules/{made.json()['id']}", headers=owner)

    assert made.json()["nextRunAt"].endswith("T09:00:00+05:30")
    assert made_in_dbos["cron_timezone"] == "Asia/Kolkata"
    assert (moved_in_dbos["cron_timezone"], moved_in_dbos["context"]) == (
        "Europe/Madrid",
        {"schedule_id": made.json()["id"]},
    )
    assert moved_at_launch["cron_timezone"] == "America/Lima"
    assert reminder_sends_at.strftime("%H:%M %Z") in ("09:00 CET", "09:00 CEST")


async def test_a_person_makes_their_schedule_in_a_chat_and_only_they_change_it(
    runtime,
):
    api = FastAPI(dependencies=[Depends(request_session)])
    api.add_exception_handler(PermissionDenied, _permission_denied_handler)
    api.add_exception_handler(exceptions.ValidationError, _validation_error_handler)
    api.include_router(schedules_router, dependencies=[Depends(current_conversation)])
    api.dependency_overrides[current_session_account] = current_account
    # The MCP surface names the tools that a schedule can call.
    create_mcp_app(api)
    owner_id = await _get_or_create_account_id(runtime.engine, "planner@example.com")
    other_id = await _get_or_create_account_id(runtime.engine, "other@example.com")
    async with get_session(runtime.engine) as session:
        chat = await Conversation.create(session, account_id=owner_id, body="Scan payments")
        _, owner_token = await PersonalAccessToken.create(session, account_id=owner_id, name="o")
        _, other_token = await PersonalAccessToken.create(session, account_id=other_id, name="x")
        await session.commit()
    owner = {"Authorization": f"Bearer {owner_token}"}
    other = {"Authorization": f"Bearer {other_token}"}
    scan = {"tool": "list_schedules", "arguments": {}, "cron": "0 */2 * * *"}
    change = {**scan, "for_each": [{}], "cron": "0 9 * * *"}

    async with asgi_client(api) as client:
        nowhere = await client.post("/api/schedules", json=scan, headers=owner)
        unknown = await client.post(
            "/api/schedules",
            json={**scan, "tool": "list_schedulez"},
            headers={**owner, CONVERSATION_HEADER: chat.id},
        )
        with confirmed_start():
            made = await client.post(
                "/api/schedules", json=scan, headers={**owner, CONVERSATION_HEADER: chat.id}
            )
        schedule_id = made.json()["id"]
        name = f"schedule:{schedule_id}"
        made_in_dbos = await DBOS.get_schedule_async(name)
        listed = await client.get("/api/schedules", headers=owner)
        hidden = await client.get("/api/schedules", headers=other)
        refused = await client.put(f"/api/schedules/{schedule_id}", json=change, headers=other)
        changed = await client.put(f"/api/schedules/{schedule_id}", json=change, headers=owner)
        changed_in_dbos = await DBOS.get_schedule_async(name)
        paused = await client.patch(
            f"/api/schedules/{schedule_id}", json={"isEnabled": False}, headers=owner
        )
        paused_in_dbos = await DBOS.get_schedule_async(name)
        paused_tools = await client.get("/api/schedules", headers=owner)
        changed_while_paused = await client.put(
            f"/api/schedules/{schedule_id}", json={**scan, "for_each": []}, headers=owner
        )
        edited_in_dbos = await DBOS.get_schedule_async(name)
        resumed = await client.patch(
            f"/api/schedules/{schedule_id}", json={"isEnabled": True}, headers=owner
        )
        resumed_in_dbos = await DBOS.get_schedule_async(name)
        kept = await client.delete(f"/api/schedules/{schedule_id}", headers=other)
        stopped = await client.delete(f"/api/schedules/{schedule_id}", headers=owner)

    assert (nowhere.status_code, unknown.status_code, made.status_code) == (422, 422, 201)
    assert made.json()["conversationId"] == chat.id
    assert (made_in_dbos["schedule"], made_in_dbos["context"]) == (
        "0 */2 * * *",
        {"schedule_id": schedule_id},
    )
    assert [each["id"] for each in listed.json()] == [schedule_id]
    assert hidden.json() == []
    assert (refused.status_code, kept.status_code) == (404, 403)
    assert (changed.json()["forEach"], changed_in_dbos["schedule"]) == (
        [{}],
        "0 9 * * *",
    )
    assert stopped.status_code == 204
    assert (paused.status_code, resumed.status_code) == (200, 200)
    assert paused_in_dbos["status"] == "PAUSED"
    assert not paused_tools.json()[0]["isEnabled"]
    assert not paused_tools.json()[0]["nextRunAt"]
    assert (edited_in_dbos["status"], edited_in_dbos["schedule"]) == ("PAUSED", scan["cron"])
    assert not changed_while_paused.json()["isEnabled"]
    assert not changed_while_paused.json()["nextRunAt"]
    assert made.json()["isEnabled"]
    assert changed.json()["isEnabled"]
    assert resumed_in_dbos["status"] == "ACTIVE"
    assert not await DBOS.get_schedule_async(name)
    async with get_session(runtime.engine) as session:
        assert (await session.get(Schedule, schedule_id)).deleted_at
        assert not await Schedule.get_or_none(session, schedule_id)


async def test_an_admin_stops_another_persons_schedule(runtime):
    api = FastAPI(dependencies=[Depends(request_session)])
    api.include_router(schedules_router)
    schedule = await _make_schedule(runtime)
    await apply_schedule(schedule)
    async with get_session(runtime.engine) as session:
        admin = Account(username="admin@example.com", role=Role.ADMIN)
        session.add(admin)
        await session.flush()
        _, token = await PersonalAccessToken.create(session, account_id=admin.id, name="a")
        await session.commit()

    async with asgi_client(api) as client:
        stopped = await client.delete(
            f"/api/schedules/{schedule.id}", headers={"Authorization": f"Bearer {token}"}
        )

    assert stopped.status_code == 204
    assert not await DBOS.get_schedule_async(schedule.schedule_name)


async def test_deleting_an_agent_stops_the_schedules_set_in_its_conversations(runtime):
    api = FastAPI(dependencies=[Depends(request_session)])
    api.include_router(agents_router)
    owner_id = await _get_or_create_account_id(runtime.engine, "agent-deleter@example.com")
    async with session_scope(runtime.engine) as session:
        owner = await session.get(Account, owner_id)
        agent = await Agent.create(session, owner=owner, name="Payments scanner", **AGENT)
    schedule = await _make_schedule(runtime, agent_id=agent.id)
    await apply_schedule(schedule)
    assert await DBOS.get_schedule_async(schedule.schedule_name)
    api.dependency_overrides[current_session_account] = lambda: owner

    async with asgi_client(api) as client:
        deleted = await client.delete(f"/api/agents/{agent.id}")

    assert deleted.status_code == 204
    assert not await DBOS.get_schedule_async(schedule.schedule_name)


async def test_a_run_stops_after_its_chat_is_deleted_with_its_agent(runtime, declared_workflows):
    class ChatRun(Workflow):
        async def run_multistep(self) -> None:
            await DBOS.recv_async("finish")

    owner_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
    async with session_scope(runtime.engine) as session:
        agent = await Agent.create(
            session, owner=await session.get(Account, owner_id), name="Release manager", **AGENT
        )
        conversation = await Conversation.create(
            session, account_id=owner_id, body="Ship it", agent_id=agent.id
        )
    conversation_token = current_conversation_id.set(conversation.id)
    try:
        with confirmed_start():
            workflow_id = await ChatRun.start(subject=None)
    finally:
        current_conversation_id.reset(conversation_token)
    await _wait_for_run(runtime.engine, workflow_id, lambda run: run.state == RunState.RUNNING)
    async with session_scope(runtime.engine) as session:
        await (await Agent.get(session, id=agent.id)).delete()
    await DBOS.send_async(workflow_id, "done", topic="finish")

    handle = await DBOS.retrieve_workflow_async(workflow_id)
    with pytest.raises(dbos_error.DBOSAwaitedWorkflowCancelledError):
        await asyncio.wait_for(handle.get_result(), timeout=15)
    report = await DBOS.retrieve_workflow_async(f"{POST_CANCEL_WORKFLOW}:{workflow_id}")
    await asyncio.wait_for(report.get_result(), timeout=15)
    async with get_session(runtime.engine) as session:
        run = await session.get(Run, workflow_id)
        assert run.state == RunState.CANCELLED
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.conversation_id == conversation.id)
            )
            == 1
        )


async def test_agent_deletion_waits_for_a_new_chat_then_marks_it(runtime):
    owner_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
    async with session_scope(runtime.engine) as session:
        agent = await Agent.create(
            session, owner=await session.get(Account, owner_id), name="Review admission", **AGENT
        )
    started = asyncio.Event()

    async def delete_agent():
        async with session_scope(runtime.engine) as session:
            deleting = await Agent.get(session, id=agent.id)
            started.set()
            await deleting.delete()

    async with session_scope(runtime.engine) as session:
        conversation = await Conversation.create(
            session, account_id=owner_id, body="Review", agent_id=agent.id
        )
        deletion = asyncio.create_task(delete_agent())
        await started.wait()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(deletion), timeout=0.1)
    await asyncio.wait_for(deletion, timeout=15)
    async with get_session(runtime.engine) as session:
        assert (await session.get(Conversation, conversation.id)).deleted_at
        with pytest.raises(PermissionDenied, match="agent was deleted"):
            await Conversation.create(session, account_id=owner_id, body="Again", agent_id=agent.id)


async def test_a_run_start_waits_for_chat_deletion_then_refuses(runtime, declared_workflows):
    class DeletedChatRun(Workflow):
        async def run_multistep(self) -> None:
            raise AssertionError("A deleted chat must start no run")

    owner_id = await _get_or_create_account_id(runtime.engine, "op@example.com")
    async with session_scope(runtime.engine) as session:
        agent = await Agent.create(
            session, owner=await session.get(Account, owner_id), name="Run admission", **AGENT
        )
        conversation = await Conversation.create(
            session, account_id=owner_id, body="Review", agent_id=agent.id
        )
    started = asyncio.Event()

    async def start_run():
        reset = current_conversation_id.set(conversation.id)
        try:
            started.set()
            await DeletedChatRun.start(subject=None, account_id=owner_id)
        finally:
            current_conversation_id.reset(reset)

    async with session_scope(runtime.engine) as session:
        await (await Agent.get(session, id=agent.id)).delete()
        start = asyncio.create_task(start_run())
        await started.wait()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(start), timeout=0.1)
    with pytest.raises(PermissionDenied, match="agent was deleted"):
        await asyncio.wait_for(start, timeout=15)
    async with get_session(runtime.engine) as session:
        assert not await session.scalar(select(Run).where(Run.conversation_id == conversation.id))


async def _list_deliveries(topic: str) -> list:
    """What the queue holds of the signals of ``topic``, the first published first."""
    rows = await DBOS.list_workflows_async(name=constants.DELIVER_SIGNAL_WORKFLOW)
    return [row for row in rows if row.input["args"][0] == topic]


async def _wait_for_deliveries(topic: str, *statuses: str) -> list:
    async with asyncio.timeout(20):
        while [row.status for row in await _list_deliveries(topic)] != list(statuses):
            await asyncio.sleep(0.05)
    return await _list_deliveries(topic)


@pytest.fixture
def quick_retries(monkeypatch):
    monkeypatch.setattr(constants, "SIGNAL_RETRY_SECONDS", 0.01)


async def test_a_signal_of_a_request_runs_its_subscribers_after_the_commit(runtime):
    received = []

    @subscribe("queue.committed", subject=Widget)
    async def receive(*, subject: Widget, count: int) -> None:
        # The worker runs it: no session of the request is here, and DBOS shows no workflow,
        # so that a start inside enters the queue in the transaction of the subscriber.
        received.append((subject.id, count, engine.get_workflow_id()))

    async with session_scope(runtime.engine) as session:
        await publish(session, "queue.committed", subject=Widget(id=7).identity, count=2)
        await asyncio.sleep(0.5)
        assert received == []

    [delivery] = await _wait_for_deliveries("queue.committed", "SUCCESS")
    assert received == [(7, 2, None)]
    assert delivery.queue_name == constants.SIGNALS_QUEUE
    async with get_session(runtime.engine) as session:
        stored = await session.scalar(
            text("SELECT inputs FROM dbos.workflow_input WHERE workflow_uuid = :id"),
            {"id": delivery.workflow_id},
        )
    # JSON, and no pickle.
    assert json.loads(stored)["positionalArgs"][:2] == [
        "queue.committed",
        {"subject": Widget(id=7).identity, "count": 2},
    ]


async def test_a_request_that_rolls_back_sends_no_signal(runtime):
    received = []

    @subscribe("queue.rolled_back")
    async def receive() -> None:
        received.append("received")

    with pytest.raises(RuntimeError):
        async with session_scope(runtime.engine) as session:
            await publish(session, "queue.rolled_back")
            raise RuntimeError

    await asyncio.sleep(0.5)
    assert received == []
    assert await _list_deliveries("queue.rolled_back") == []


async def test_an_event_that_a_command_publishes_with_no_session_enters_the_queue_at_once(
    runtime, monkeypatch
):
    monkeypatch.setattr("druks.webhooks.base.event_registry", EventRegistry())

    class Counted(WebhookEvent):
        name = "queue.no_session"

        count: int

    received = []

    @subscribe("queue.no_session")
    async def receive(*, count: int) -> None:
        received.append(count)

    await Counted(count=1).publish()

    await _wait_for_deliveries("queue.no_session", "SUCCESS")
    assert received == [1]


async def test_a_grant_that_a_request_finds_revoked_sends_its_signal_when_the_request_fails(
    runtime, monkeypatch
):
    """The refresh revokes the grant in a session of its own, commits, and then raises. The
    request rolls back, and the signal must not go with it."""
    received = []

    @subscribe("oauth.disconnected")
    async def receive(**facts) -> None:
        received.append(facts)

    monkeypatch.setattr(
        "druks.services.oauth._http",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"error": "bad_refresh_token"})
            )
        ),
    )
    client = OauthClient(
        provider="queue-oauth",
        authorization_endpoint="https://auth.acme.test/authorize",
        token_endpoint="https://auth.acme.test/token",
        client_id="client-123",
        client_secret="secret-123",
        is_grant_revoked=Github.Authentication.is_grant_revoked,
    )
    async with session_scope(runtime.engine) as session:
        grant = await VaultSecret.connect(
            session,
            Audience.service("queue-oauth"),
            refresh_token="old",
            account_id=None,
            scopes=[],
        )

    with pytest.raises(SignedOutError):
        async with session_scope(runtime.engine) as session:
            connection = await session.get(VaultSecret, grant.id)
            await client.get_access_token(session, connection=connection)

    async with asyncio.timeout(20):
        while not received:
            await asyncio.sleep(0.05)
    assert received == [{"provider": "queue-oauth", "connection_id": grant.id, "account_id": None}]


async def test_the_signals_of_one_request_run_one_at_a_time_in_their_order(runtime):
    done = []

    @subscribe("queue.ordered")
    async def receive(*, count: int) -> None:
        done.append(f"start {count}")
        # The first is the slow one.
        await asyncio.sleep(0.6 if count == 1 else 0)
        done.append(f"end {count}")

    async with session_scope(runtime.engine) as session:
        for count in (1, 2, 3):
            await publish(session, "queue.ordered", count=count)

    await _wait_for_deliveries("queue.ordered", "SUCCESS", "SUCCESS", "SUCCESS")
    assert done == ["start 1", "end 1", "start 2", "end 2", "start 3", "end 3"]


async def test_the_signals_of_two_requests_do_not_wait_for_each_other(runtime):
    release, second_done = asyncio.Event(), asyncio.Event()

    @subscribe("queue.independent")
    async def receive(*, request: str) -> None:
        if request == "first":
            await release.wait()
        else:
            second_done.set()

    try:
        async with session_scope(runtime.engine) as session:
            await publish(session, "queue.independent", request="first")
        async with session_scope(runtime.engine) as session:
            await publish(session, "queue.independent", request="second")
        async with asyncio.timeout(10):
            await second_done.wait()
    finally:
        release.set()
    await _wait_for_deliveries("queue.independent", "SUCCESS", "SUCCESS")


async def test_a_subscriber_that_fails_twice_leaves_nothing_of_the_tries_that_failed(
    runtime, quick_retries
):
    started = []

    @subscribe("queue.fails_twice")
    async def receive() -> None:
        started.append(await runtime.RecordFeedback.start(subject=None, repo="owner/fails-twice"))
        if len(started) < 3:
            raise RuntimeError("not yet")

    async with session_scope(runtime.engine) as session:
        await publish(session, "queue.fails_twice")

    await _wait_for_deliveries("queue.fails_twice", "SUCCESS")
    assert len(started) == 3
    await _wait_for_run(runtime.engine, started[2], lambda run: run.state == RunState.FINISHED)
    for run_id in started[:2]:
        assert not await _get_run(runtime.engine, run_id)
        assert not await DBOS.get_workflow_status_async(run_id)


async def test_a_subscriber_that_always_fails_ends_its_signal_and_holds_no_other(
    runtime, quick_retries, caplog
):
    tries, received = [], []

    @subscribe("queue.fails")
    async def fail() -> None:
        tries.append("try")
        raise RuntimeError("never")

    @subscribe("queue.after_failure")
    async def receive(*, request: str) -> None:
        received.append(request)

    async with session_scope(runtime.engine) as session:
        await publish(session, "queue.fails")
        await publish(session, "queue.after_failure", request="same")
    async with session_scope(runtime.engine) as session:
        await publish(session, "queue.after_failure", request="next")

    [failed] = await _wait_for_deliveries("queue.fails", "ERROR")
    await _wait_for_deliveries("queue.after_failure", "SUCCESS", "SUCCESS")
    assert len(tries) == constants.SIGNAL_ATTEMPTS == 5
    assert sorted(received) == ["next", "same"]
    [logged] = [record for record in caplog.records if "failed for good" in record.message]
    assert "queue.fails" in logged.message
    assert failed.workflow_id in logged.message


async def test_the_wait_before_each_new_try_doubles(runtime, monkeypatch):
    waits = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(engine, "sleep", sleep)

    @subscribe("queue.waits")
    async def fail() -> None:
        raise RuntimeError("never")

    async with session_scope(runtime.engine) as session:
        await publish(session, "queue.waits")

    await _wait_for_deliveries("queue.waits", "ERROR")
    assert waits == [2, 4, 8, 16]


async def test_a_signal_that_a_subscriber_publishes_runs_inside_its_delivery(runtime):
    done = []

    @subscribe("queue.outer")
    async def outer() -> None:
        await publish(db_session(), "queue.inner")
        done.append("outer")

    @subscribe("queue.inner")
    async def inner() -> None:
        done.append("inner")

    async with session_scope(runtime.engine) as session:
        await publish(session, "queue.outer")

    await _wait_for_deliveries("queue.outer", "SUCCESS")
    assert done == ["inner", "outer"]
    assert await _list_deliveries("queue.inner") == []


async def test_a_start_that_follows_a_delivery_belongs_to_its_actor_and_names_no_person(runtime):
    actor_id = await _get_or_create_account_id(runtime.engine, "signal-actor@example.com")
    person_id = await _get_or_create_account_id(runtime.engine, "signal-person@example.com")
    async with session_scope(runtime.engine) as session:
        await VaultSecret.connect(
            session,
            audience=Audience.mcp("signal-provider"),
            account_id=actor_id,
            refresh_token="signal-token",
            scopes=[],
            identity={"authority": "https://github.com", "subject": "signal-person"},
            identity_status=IdentityStatus.RESOLVED,
        )
    started = []

    @subscribe("queue.starts")
    async def receive() -> None:
        started.append(
            await runtime.SampleFlow.start(
                subject=Widget(id=616161), account_id=person_id, repo="owner/signal-actor"
            )
        )

    account_token = current_account_id.set(person_id)
    delivery_token = current_delivery.set(Delivery("github", "1", "signal-person"))
    try:
        async with session_scope(runtime.engine) as session:
            await publish(session, "queue.starts")
    finally:
        current_delivery.reset(delivery_token)
        current_account_id.reset(account_token)

    await _wait_for_deliveries("queue.starts", "SUCCESS")
    [run_id] = started
    try:
        assert (await _get_run(runtime.engine, run_id)).account_id == actor_id
        async with get_session(runtime.engine) as session:
            [scheduled] = await session.scalars(
                select(Event).where(
                    Event.type == WorkflowEvent.SCHEDULED,
                    Event.payload["run"].as_string() == run_id,
                )
            )
        assert "person" not in scheduled.payload
    finally:
        await DBOS.cancel_workflow_async(run_id)


async def test_a_start_that_druks_refuses_ends_its_signal_at_the_first_try(
    runtime, monkeypatch, caplog
):
    async def exists_for_app(cls, session, app):
        return True

    monkeypatch.setattr(Team, "exists_for_app", classmethod(exists_for_app))
    tries = []

    @subscribe("queue.refused")
    async def receive() -> None:
        tries.append("try")
        await runtime.RecordFeedback.start(subject=None, repo="owner/refused")

    delivery_token = current_delivery.set(Delivery("github", "1", "nobody"))
    with caplog.at_level("INFO", logger="druks.durable.deliveries"):
        try:
            async with session_scope(runtime.engine) as session:
                await publish(session, "queue.refused")
        finally:
            current_delivery.reset(delivery_token)
        await _wait_for_deliveries("queue.refused", "SUCCESS")

    assert tries == ["try"]
    assert "signal refused: queue.refused" in caplog.text


async def test_a_start_that_nobody_confirmed_ends_its_signal_with_an_error(runtime, caplog):
    """A route that forgot ``require_start_confirmation()``."""

    @subscribe("queue.unconfirmed")
    async def receive() -> None:
        await runtime.RecordFeedback.start(subject=None, repo="owner/unconfirmed")

    scope_token = current_key_scope.set("box")
    try:
        async with session_scope(runtime.engine) as session:
            await publish(session, "queue.unconfirmed")
    finally:
        current_key_scope.reset(scope_token)
    await _wait_for_deliveries("queue.unconfirmed", "SUCCESS")

    [logged] = [record for record in caplog.records if "queue.unconfirmed" in record.message]
    assert logged.levelname == "ERROR"
    assert runtime.RecordFeedback.kind in logged.message
    assert "require_start_confirmation" in logged.message


async def test_a_run_delivers_what_it_publishes_itself_under_the_same_step_names(runtime):
    received = []

    @subscribe("test.revision", workflow=runtime.AnnounceFlow)
    async def receive(*, subject: Widget, revision: int) -> None:
        received.append((revision, bool(engine.get_workflow_id())))

    run_id = await runtime.AnnounceFlow.start(subject=Widget(id=4242))
    marker = f"announced:{run_id}"
    await _wait_for_run(runtime.engine, run_id, lambda run: SINK.count(marker) == 1)
    await DBOS.resume_workflow_async(run_id)
    await _wait_for_run(runtime.engine, run_id, lambda run: run.state == RunState.FINISHED)

    assert received == [(1, True), (2, True)]
    steps = await DBOS.list_workflow_steps_async(run_id, load_output=False)
    # A run that waited through an upgrade replays these names.
    assert [step["function_name"] for step in steps] == [
        "run.running",
        "run.running:propagate",
        "test.revision",
        "test.revision:propagate",
        "test.revision",
        "test.revision:propagate",
        "run.finished",
        "run.finished:propagate",
    ]
