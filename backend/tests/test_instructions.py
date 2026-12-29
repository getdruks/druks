import asyncio
import json
from collections.abc import Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from conftest import connect_provider, connect_service, installation_key, make_agent_result
from drukbox_sdk import Secret
from drukbox_sdk.exceptions import SandboxConflictError, SandboxValidationError
from druks import workflows
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.apps import App
from druks.browser import BrowserClient, BrowserSession
from druks.browser.agent_browsers import AgentBrowser
from druks.browser.exceptions import BrowserProfileNeededError
from druks.browser.models import BrowserProfile
from druks.chat.constants import CREDIT_WAIT_MESSAGE
from druks.chat.service import report_resume, report_wait
from druks.db import db_session
from druks.durable import AgentCall, FatalError, WorkflowError
from druks.durable.dbos_state import workflow_status
from druks.durable.engine import _step_engine
from druks.durable.models import Run
from druks.exceptions import ObjectNotFound
from druks.files import File
from druks.harnesses.artifacts import write_cost
from druks.harnesses.claude import ClaudeHarness
from druks.harnesses.config import get_config
from druks.harnesses.constants import (
    INVALID_OUTPUT_RETRY_PROMPT,
    RETRY_PROMPT,
    USAGE_LIMIT_FILES_BACK_RETRY_PROMPT,
    USAGE_LIMIT_RETRY_PROMPT,
)
from druks.harnesses.credit import CreditAnswer, ModelCredit
from druks.harnesses.exceptions import (
    HarnessAuthError,
    HarnessCreditError,
    HarnessError,
    HarnessFirstByteTimeoutError,
    HarnessInvalidOutputError,
    HarnessNotConnectedError,
    HarnessOverloadedError,
    HarnessRateLimitError,
    HarnessSandboxProvisioningError,
    HarnessUsageLimitError,
    Retry,
)
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import AnthropicProvider
from druks.lessons.enums import LessonState
from druks.lessons.models import Lesson
from druks.models import Base
from druks.notifications.constants import SEND_WORKFLOW
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.registry import service_registry
from druks.sandbox import Sandbox
from druks.sandbox.client import sandbox_client
from druks.sandbox.datastructures import McpServer, SandboxSecret
from druks.sandbox.exceptions import SandboxDownloadError, SandboxUploadError
from druks.sandbox.host import Host
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.schemas import InstructionOutput
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services import Resource, Service
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import Skill, SkillCollection
from druks.testing import make_settings, seed_call, seed_run
from druks.usage.models import UsageScrape
from druks.user_settings.models import InstallationSettings, SettingsOverride
from druks.workspaces import Workspace
from druks_field_notes.workflows import Summarize
from pydantic import BaseModel, SecretStr
from sqlalchemy import func, select


class DummyOutput(InstructionOutput):
    ok: bool


class FileOutput(InstructionOutput):
    image: File


# This session sits outside an app class. It joins no registry.
ATLAS = BrowserSession(site="atlas.example", read_only=True)


class Probes(App):
    name = "agent_probes"
    dummy = workflows.Instruction(prompt="dummy/agent.md", contract=DummyOutput)
    file = workflows.Instruction(prompt="dummy/agent.md", contract=FileOutput)
    browser_probe = workflows.Instruction(
        prompt="dummy/agent.md",
        contract=DummyOutput,
        browser=ATLAS,
        browser_client=BrowserClient.PINCHTAB,
    )


DUMMY_INSTRUCTION = Probes.dummy
FILE_INSTRUCTION = Probes.file
BROWSER_INSTRUCTION = Probes.browser_probe


def declare(**fields) -> workflows.Instruction:
    """An instruction of a one-off app, for a test that needs its own."""

    class OneOff(App):
        name = "one_off"
        agent = workflows.Instruction(**fields)

    return OneOff.agent


@pytest.fixture(autouse=True)
async def _seed_run_for_record(druks_db):
    # An agent call records an AgentCall row, and that row refers to its run.
    await seed_run(druks_db, kind=Summarize.kind, run_id="wf-9")


@pytest.fixture(autouse=True)
async def _connected_claude(druks_db):
    # A run refuses to dispatch on an unconnected harness. The tests here resolve to
    # Claude models. This fixture connects Claude once.
    await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "test-token"}})


def _patch_runtime(monkeypatch, tmp_path, payload):
    """Pin the settings and the prompt. Return a fake sandbox that captures the run_agent
    call. The agent's model, effort, and timeout resolve through the override store in the
    test ``druks_db``."""

    @asynccontextmanager
    async def lease(self, *, host_id):
        yield

    monkeypatch.setattr("druks.sandbox.client.Client.lease", lease)
    settings = MagicMock()
    settings.artifacts_dir = tmp_path
    settings.timezone = "Europe/Madrid"
    monkeypatch.setattr(workflows, "get_settings", lambda: settings)

    async def _template(name, *, repo):
        async def render_async(**_context):
            return f"PROMPT:{name}:repo={repo}"

        return SimpleNamespace(render_async=render_async)

    monkeypatch.setattr(workflows, "get_template", _template)
    sandbox = Host(record=SimpleNamespace(id="host-test", ssh_username="root"))  # type: ignore[arg-type]
    sandbox.run_agent = AsyncMock(
        return_value=make_agent_result(payload, agent=DUMMY_INSTRUCTION.id)
    )
    # The agent leaves no file of its own on the box.
    sandbox.download_work_files = AsyncMock()
    sandbox.upload_work_files = AsyncMock()
    return sandbox


async def _identities(run_id: str) -> list[SandboxIdentity]:
    rows = await db_session().scalars(
        select(SandboxIdentity).where(SandboxIdentity.run_id == run_id).order_by(SandboxIdentity.id)
    )
    return list(rows)


def _patch_ephemeral(monkeypatch, box):
    # Without a warm context, the runner's VM comes from ephemeral(). The fake yields the
    # box. The base Workspace then wraps it and calls its run_agent.
    @asynccontextmanager
    async def ephemeral(self, *, idempotency_key=None, **_kwargs):
        yield box

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)


@pytest.fixture
async def current_run():
    # An agent call reads its workflow from current_workflow. The fixture sets it as the
    # run engine does.
    workflow = workflows.Workflow()
    workflow.account = await Account.get_default(db_session())
    workflow.account_id = workflow.account.id
    workflow._workflow_id = "wf-9"
    workflow.kind = "test"
    token = workflows.current_workflow.set(workflow)
    yield workflow
    workflows.current_workflow.reset(token)


@pytest.fixture
def _inline_agent_steps(monkeypatch, direct_steps):
    """Return the options of each step that ran in place. Also return the durable sleep,
    which returns at once."""
    sleep = AsyncMock()
    monkeypatch.setattr(workflows.DBOS, "sleep_async", sleep)
    return direct_steps, sleep


@pytest.fixture
def in_step():
    """Run the test's agent call inside an enclosing @step."""
    token = workflows._in_step.set(True)
    yield
    workflows._in_step.reset(token)


BROWSER_SERVER = McpServer(
    name="browser", url="https://druks.example/mcp", bearer_token_env_var="MCP_BROWSER_TOKEN"
)


@pytest.fixture
async def lent_browser(druks_db, monkeypatch):
    """The browsers the calls borrow, each lent with one stored key."""
    key = await VaultSecret.store(
        druks_db,
        SecretKind.STATIC,
        "mcp:browser test",
        secrets={"value": "Bearer key"},
    )
    lent = []

    @asynccontextmanager
    async def lend(session, client, *, account_id, workflow, call_id):
        lent.append((session, client, account_id, workflow, call_id))
        yield BROWSER_SERVER, SecretRef(name="mcp_browser_token", secret_id=key.id)

    monkeypatch.setattr(AgentBrowser, "lend", lend)
    return lent


def test_an_instruction_takes_a_template_path_or_the_prompt_itself_never_both():
    with pytest.raises(TypeError, match="Pass one of them"):
        workflows.Instruction(contract=DummyOutput, prompt="dummy/agent.md", prompt_text="Look.")


def test_a_browser_instruction_drives_with_the_pinchtab_client():
    with pytest.raises(TypeError, match="needs browser_client=BrowserClient.PINCHTAB"):
        workflows.Instruction(contract=DummyOutput, browser=ATLAS)
    with pytest.raises(TypeError, match="needs browser_client=BrowserClient.PINCHTAB"):
        workflows.Instruction(
            contract=DummyOutput, browser=ATLAS, browser_client=BrowserClient.PLAYWRIGHT
        )
    with pytest.raises(TypeError, match="needs browser="):
        workflows.Instruction(contract=DummyOutput, browser_client=BrowserClient.PINCHTAB)


async def test_an_agent_browser_gets_its_own_box_and_the_browser_server(
    druks_db, tmp_path, monkeypatch, current_run, lent_browser
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    boxes = []

    @asynccontextmanager
    async def fake_ephemeral(self, *, idempotency_key=None, secrets=None, **_kwargs):
        boxes.append((idempotency_key, secrets))
        yield sandbox

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", fake_ephemeral)
    monkeypatch.setattr(current_run, "_lease_host", AsyncMock(side_effect=AssertionError))
    other = McpServer(name="tracker", url="https://tracker.example/mcp")
    resolve = AsyncMock(return_value=((other,), []))
    monkeypatch.setattr(Workspace, "get_all_mcp_servers", resolve)

    assert await BROWSER_INSTRUCTION._run(workflow_id="wf-9") == DummyOutput(ok=True)

    [(session, client, account_id, workflow, call_id)] = lent_browser
    assert (session, client, account_id) == (ATLAS, BrowserClient.PINCHTAB, current_run.account_id)
    # A person stands behind the run, so its agent borrows as the workflow.
    assert workflow == current_run.kind
    [(key, secrets)] = boxes
    assert key.startswith(f"wf-9:{call_id}:")
    assert "mcp_browser_token" in secrets
    kwargs = sandbox.run_agent.await_args.kwargs
    assert kwargs["mcp_servers"] == (other, BROWSER_SERVER)


@pytest.fixture
async def person_asks(druks_db, summarize, monkeypatch):
    """A workflow with a person behind it. Its agent call needs a browser profile one
    time. The fixture returns the questions that the workflow asks, each as the
    parked run keeps it."""
    summarize.account = await Account.get_or_create(druks_db, "op@example.com")
    summarize.account_id = summarize.account.id
    asks = []

    async def answer(*_args, **_kwargs):
        parked = await druks_db.get(Run, summarize.workflow_id, populate_existing=True)
        asks.append(parked.input_request)
        return {"action": "continue"}

    monkeypatch.setattr(workflows.DBOS, "recv_async", answer)
    return asks


async def test_a_workflow_waits_for_the_allow_of_its_person_and_then_runs_the_step_again(
    druks_db, monkeypatch, summarize, person_asks
):
    """The agent of the step needs a Ready profile of the person. The workflow asks
    with one Allow button, keeps the answer on the profile, and calls the agent again."""
    profile = await BrowserProfile.create(
        druks_db, account=summarize.account, site="atlas.example", is_read_only=True
    )
    await profile.save_login(b'{"cookies": [], "origins": []}')
    needed = BrowserProfileNeededError(profile.id, profile.site, is_ready=profile.is_ready)
    run = AsyncMock(side_effect=[needed, DummyOutput(ok=True)])
    monkeypatch.setattr(workflows.Instruction, "_run", run)

    assert await BROWSER_INSTRUCTION() == DummyOutput(ok=True)

    [ask] = person_asks
    assert ask["label"] == "Allow Summarize to use your browser profile for atlas.example?"
    assert ask["controls"] == [{"id": "continue", "label": "Allow", "note_required": False}]
    assert (ask["approver"], ask["allows"]) == (summarize.account.username, profile.id)
    await druks_db.refresh(profile)
    assert profile.workflows == [Summarize.kind]


async def test_a_workflow_asks_its_person_to_sign_in_when_the_profile_is_not_ready(
    druks_db, monkeypatch, summarize, person_asks
):
    """The question has no button. It links to the sign-in window of the profile, and
    the save of that window is the answer."""
    profile = await BrowserProfile.create(
        druks_db, account=summarize.account, site="atlas.example", is_read_only=True
    )
    needed = BrowserProfileNeededError(profile.id, profile.site, is_ready=profile.is_ready)
    run = AsyncMock(side_effect=[needed, DummyOutput(ok=True)])
    monkeypatch.setattr(workflows.Instruction, "_run", run)

    assert await BROWSER_INSTRUCTION() == DummyOutput(ok=True)

    [ask] = person_asks
    assert ask["label"] == (
        "Sign in to atlas.example, so that Summarize can use your browser profile."
    )
    assert ask["controls"] == []
    [link] = ask["context"]
    assert (link["label"], link["url"]) == (
        "Sign in",
        f"/browsers/profiles/{profile.id}/login?run={summarize.workflow_id}",
    )
    await druks_db.refresh(profile)
    assert profile.workflows == [Summarize.kind]


async def test_every_call_holds_the_rig_key_of_the_run_and_only_allow_rig_gets_the_tool(
    druks_db, tmp_path, monkeypatch, current_run
):
    """A warm box comes from the first call of a run. Every call then presents the run's
    key for the rig tool. A retried call presents the same key, which finds its box again."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    settings = make_settings(
        tmp_path, urls={"webhook_host": "druks.example", "mcp_url": "http://100.64.0.5/mcp"}
    )
    monkeypatch.setattr("druks.mcp.inbound.get_settings", lambda: settings)
    monkeypatch.setattr(Sandbox, "build", AsyncMock(return_value=SimpleNamespace(id="tpl")))

    class RigWorkspace(Workspace):
        @classmethod
        async def get_rig(cls, subject):
            return Sandbox(setup="setup.sh", script="apt-get install -y redis")

    monkeypatch.setattr(current_run, "workspace_class", RigWorkspace)
    rig_instruction = declare(prompt="dummy/agent.md", contract=DummyOutput, allow_rig=True)

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9")
    await rig_instruction._run(workflow_id="wf-9")

    plain, allowed = await _identities("wf-9")
    [plain_key] = [ref.secret_id for ref in plain.secret_refs if ref.name == "mcp_rig_token"]
    [allowed_key] = [ref.secret_id for ref in allowed.secret_refs if ref.name == "mcp_rig_token"]
    assert plain_key == allowed_key
    plain_call, allowed_call = sandbox.run_agent.await_args_list
    assert [server.name for server in plain_call.kwargs["mcp_servers"]] == []
    assert [server.name for server in allowed_call.kwargs["mcp_servers"]] == ["rig"]


async def test_a_replayed_call_starts_no_browser(monkeypatch, current_run, lent_browser):
    async def replay(options, function, *_args):
        return DummyOutput(ok=True)

    monkeypatch.setattr(workflows.DBOS, "run_step_async", replay)

    assert await BROWSER_INSTRUCTION() == DummyOutput(ok=True)
    assert lent_browser == []


@pytest.fixture
def shared_boxes(monkeypatch, current_run, in_step):
    """The run shares a sandbox. ``opened`` holds the id of each box that it opened.
    ``lease`` gives a call its handle of the box, and its workspace. The call is of the
    agent ``agent`` with ``skills`` on ``harness``, with the sign-in ``sign_in`` and the
    repository ``repo``. It goes on with the call that works on ``running_host_id``."""
    opened = []

    async def provision(self, **_kwargs):
        opened.append(f"host-{len(opened) + 1}")
        return Host(record=SimpleNamespace(id=opened[-1], ssh_username="root"))  # type: ignore[arg-type]

    @asynccontextmanager
    async def attach(self, *, host_id):
        yield Host(record=SimpleNamespace(id=host_id, ssh_username="root"))  # type: ignore[arg-type]

    async def lease(
        *,
        agent="a.look",
        harness="claude",
        skills=("beta",),
        sign_in=None,
        repo="acme/site",
        running_host_id=None,
    ):
        workspace = SimpleNamespace(repo=repo, prepare=AsyncMock(), prepare_folder=AsyncMock())
        refs = []
        if sign_in:
            refs = [SecretRef(name="notes", secret_id=sign_in, host="notes.example")]
        host = await current_run._lease_shared_host(
            SimpleNamespace(harness=harness, secrets_hash="one-key", secrets={}),  # type: ignore[arg-type]
            refs,
            {},
            agent=agent,
            skills=skills,
            include_plugins=False,
            workspace=workspace,  # type: ignore[arg-type]
            connections=[],
            running_host_id=running_host_id,
        )
        return host, workspace

    monkeypatch.setattr("druks.sandbox.client.Client.provision", provision)
    monkeypatch.setattr("druks.sandbox.client.Client.attach", attach)
    monkeypatch.setattr(workflows, "get_template_id", AsyncMock(return_value="tpl"))
    monkeypatch.setattr(current_run, "_shared_sandbox", "run-1")
    return SimpleNamespace(opened=opened, lease=lease)


@pytest.mark.parametrize(
    "other",
    [
        {"sign_in": "sign-in-of-another-account"},
        {"skills": ("alpha",)},
        {"repo": "acme/docs"},
        # Claude Code and OpenCode can run on one provider key.
        {"harness": "opencode"},
    ],
)
async def test_an_agent_that_differs_from_the_shared_box_gets_none_and_the_box_stays(
    druks_db, shared_boxes, other
):
    first, _ = await shared_boxes.lease()

    differing, _ = await shared_boxes.lease(**other)
    second, _ = await shared_boxes.lease(agent="a.study")

    assert differing is None
    assert (first.id, second.id, shared_boxes.opened) == ("host-1", "host-1", ["host-1"])
    # Two agents that can work at the same time have a folder each.
    assert first.work_root != second.work_root


async def test_a_call_in_a_shared_box_gets_an_empty_folder_at_the_path_of_its_instruction(
    druks_db, shared_boxes
):
    first, opening = await shared_boxes.lease()
    second, following = await shared_boxes.lease()
    # This call goes on with the call that works in the box, so its files stay.
    going_on, kept = await shared_boxes.lease(running_host_id="host-1")

    assert first.work_root == second.work_root == going_on.work_root
    assert first.work_root.startswith("/root/work/agents/")
    # Only the call that opens the box readies it, with its one clone.
    assert (opening.prepare.await_count, following.prepare.await_count) == (1, 0)
    assert (opening.prepare_folder.await_count, following.prepare_folder.await_count) == (1, 1)
    kept.prepare_folder.assert_not_awaited()


async def test_run_outside_workflow_raises():
    with pytest.raises(WorkflowError, match="inside a workflow"):
        await DUMMY_INSTRUCTION(repo="acme/widget")


async def test_run_refuses_an_instruction_with_no_id():
    # No App holds this instruction. Its call names nobody.
    loose = workflows.Instruction(prompt="dummy/agent.md", contract=DummyOutput)
    with pytest.raises(WorkflowError, match="runs under its own id"):
        await loose(repo="acme/widget")


async def test_run_refuses_unconnected_harness(druks_db, tmp_path, monkeypatch, current_run):
    # The call raises when it resolves the harness, before any VM work.
    await (
        await VaultSecret.lookup(
            druks_db,
            SecretKind.SUBSCRIPTION,
            Audience.provider("anthropic"),
            account_id=current_run.account_id,
        )
    ).revoke("user")
    _patch_runtime(monkeypatch, tmp_path, {"ok": True})

    @asynccontextmanager
    async def ephemeral(self, **_kwargs):
        pytest.fail("the call provisioned a box")
        yield

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)

    with pytest.raises(HarnessNotConnectedError, match="connect your Anthropic subscription"):
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9")


async def test_declaration_drives_run_agent_call(druks_db, tmp_path, monkeypatch, current_run):
    # The declaration and the operator default drive what run_agent sees (model, schema,
    # artifact dir, timeout). _run() returns the validated contract.
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)

    result = await DUMMY_INSTRUCTION._run(workflow_id="wf-9", repo="acme/widget")

    assert result == DummyOutput(ok=True)
    config = await get_config(
        db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    harness, manifest = sandbox.run_agent.await_args.args
    assert harness.name == "claude"
    assert harness.model == config.model
    assert manifest.harness == "claude"
    kwargs = sandbox.run_agent.await_args.kwargs
    assert kwargs["agent"] == DUMMY_INSTRUCTION.id
    assert kwargs["timeout"] == config.timeout
    assert kwargs["schema"] == DummyOutput.model_json_schema()
    assert kwargs["prompt"] == "PROMPT:dummy/agent.md:repo=acme/widget"
    assert kwargs["artifact_dir"] == tmp_path / "run-wf-9"
    assert kwargs["include_plugins"] is True
    assert kwargs["hooks"] == {}
    assert "model" not in kwargs


async def _install_skills() -> None:
    await SkillCollection.create(
        db_session(),
        source="https://github.com/o/r",
        name="o/r",
        skills=[
            InstalledSkill(name="alpha", description="one", path="/p/alpha", content_hash="a"),
            InstalledSkill(name="beta", description="two", path="/p/beta", content_hash="b"),
        ],
    )


async def _create_agent(skills: list[str], services: Sequence[str] = ()) -> Agent:
    await _install_skills()
    return await Agent.create(
        db_session(),
        owner=await Account.get_default(db_session()),
        name="Price watcher",
        description="Watches prices.",
        instructions="Report prices in euros.",
        skills=skills,
        services=list(services),
        harness="claude",
        model="anthropic/claude-sonnet-4-6",
        is_private=True,
    )


async def test_a_call_as_an_agent_runs_its_prompt_model_and_skills(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    agent = await _create_agent(skills=["alpha"])

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id)

    harness, manifest = sandbox.run_agent.await_args.args
    assert harness.model == "anthropic/claude-sonnet-4-6"
    assert manifest.skills == ("alpha",)
    prompt = sandbox.run_agent.await_args.kwargs["prompt"]
    assert prompt.startswith("You are Price watcher.\n\nWatches prices.\n\nReport prices in euros.")


async def test_a_call_as_an_agent_runs_at_the_effort_of_the_agent(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    for effort in ("low", "max"):
        agent = await Agent.create(
            db_session(),
            owner=await Account.get_default(db_session()),
            name=f"Reviewer at {effort}",
            description="Reviews changes.",
            instructions="Read the diff.",
            skills=[],
            services=[],
            harness="claude",
            model="anthropic/claude-sonnet-4-6",
            is_private=True,
            effort=effort,
        )
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id)

    efforts = [call.args[0].effort for call in sandbox.run_agent.await_args_list]
    assert efforts == ["low", "max"]


async def test_a_call_as_an_agent_reads_its_accepted_lessons_after_its_prompt_and_records_them(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    agent = await _create_agent(skills=[])
    accepted = Lesson(
        agent_id=agent.id,
        text="Round each price to the cent.",
        state=LessonState.ACCEPTED,
        corrected_by=agent.owner_id,
    )
    retired = Lesson(
        agent_id=agent.id,
        text="Report prices in dollars.",
        state=LessonState.RETIRED,
        corrected_by=agent.owner_id,
    )
    db_session().add_all([accepted, retired])
    await db_session().flush()

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id)

    prompt = sandbox.run_agent.await_args.kwargs["prompt"]
    assert prompt.startswith(
        "You are Price watcher.\n\nWatches prices.\n\nReport prices in euros.\n\n"
        "The people who work with you taught you these rules. Follow each one:\n"
        "- Round each price to the cent.\n\n"
    )
    assert "Report prices in dollars." not in prompt


async def test_a_call_as_an_agent_holds_the_sign_in_at_the_services_that_it_lists(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    prepare_sandbox = AsyncMock()
    monkeypatch.setattr(service_registry.get("github"), "prepare_sandbox", prepare_sandbox)
    sign_in = await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=current_run.account_id,
        refresh_token="ghr_one",
        scopes=[],
        identity={"authority": "https://github.com", "subject": "1", "login": "octocat"},
    )
    listed = await _create_agent(skills=[], services=["github"])

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=listed.id)

    [identity] = await _identities("wf-9")
    [ref] = await db_session().scalars(
        select(SecretRef).where(SecretRef.identity_id == identity.id, SecretRef.name == "github")
    )
    assert (ref.secret_id, ref.host) == (sign_in.id, "github.com")
    [(host, connection)] = [args for args, _ in prepare_sandbox.await_args_list]
    assert (host, connection.id) == (sandbox, sign_in.id)
    assert (
        "The person's sign-ins:\n"
        "- GitHub is connected as the person's own account (login: octocat)."
        in (sandbox.run_agent.await_args.kwargs["prompt"])
    )


async def test_a_call_as_an_agent_that_lists_no_service_holds_no_sign_in(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=current_run.account_id,
        refresh_token="ghr_one",
        scopes=[],
        identity={"authority": "https://github.com", "subject": "1", "login": "octocat"},
    )
    agent = await _create_agent(skills=[])

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id)

    [identity] = await _identities("wf-9")
    refs = await db_session().scalars(
        select(SecretRef).where(SecretRef.identity_id == identity.id, SecretRef.name == "github")
    )
    assert list(refs) == []


async def test_a_call_as_an_agent_holds_no_sign_in_at_a_service_that_it_does_not_keep(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=current_run.account_id,
        refresh_token="ghr_one",
        scopes=[],
        identity={"authority": "https://github.com", "subject": "1", "login": "octocat"},
    )
    agent = await _create_agent(skills=[], services=["github"])

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id, agent_services=[])

    [identity] = await _identities("wf-9")
    refs = await db_session().scalars(
        select(SecretRef).where(SecretRef.identity_id == identity.id, SecretRef.name == "github")
    )
    assert list(refs) == []
    assert "GitHub is connected" not in sandbox.run_agent.await_args.kwargs["prompt"]


@pytest.mark.parametrize("giver", ["workspace", "step"])
async def test_a_call_as_an_agent_holds_the_token_of_its_workflow_and_not_the_sign_in(
    druks_db, tmp_path, monkeypatch, current_run, giver
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    monkeypatch.setattr(service_registry.get("github"), "prepare_sandbox", AsyncMock())
    card = await connect_service("github", identity={}, secrets={"private_key": "pem"})
    await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=current_run.account_id,
        refresh_token="ghr_one",
        scopes=[],
        identity={"authority": "https://github.com", "subject": "1", "login": "octocat"},
    )
    agent = await _create_agent(skills=[], services=["github"])
    secrets = (
        SandboxSecret(
            name="github", secret_id=card.id, resources=("acme/widgets",), host="github.com"
        ),
    )
    if giver == "workspace":
        monkeypatch.setattr(Workspace, "get_secrets", AsyncMock(return_value=secrets))
        secrets = ()

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id, secrets=secrets)

    [identity] = await _identities("wf-9")
    [ref] = await db_session().scalars(
        select(SecretRef).where(SecretRef.identity_id == identity.id, SecretRef.name == "github")
    )
    assert (ref.secret_id, ref.resources) == (card.id, ["acme/widgets"])
    assert "octocat" not in sandbox.run_agent.await_args.kwargs["prompt"]


async def test_a_call_prepares_the_box_for_its_workspace_rows_before_the_sign_ins(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    prepare_sandbox = AsyncMock()
    monkeypatch.setattr(service_registry.get("github"), "prepare_sandbox", prepare_sandbox)
    card = await connect_service("github", identity={}, secrets={"private_key": "pem"})
    sign_in = await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=current_run.account_id,
        refresh_token="ghr_one",
        scopes=[],
        identity={"authority": "https://github.com", "subject": "1", "login": "octocat"},
    )
    agent = await _create_agent(skills=[], services=["github"])
    # An MCP server's row also names github, and it is no row of the service.
    server_row = await VaultSecret.connect(
        druks_db, Audience.mcp("github"), account_id=None, refresh_token="mcp", scopes=[]
    )
    secrets = [
        SandboxSecret(name="repo_token", secret_id=card.id, host="github.com"),
        SandboxSecret(name="github_mcp", secret_id=server_row.id, host="github.com"),
    ]
    monkeypatch.setattr(Workspace, "get_secrets", AsyncMock(return_value=secrets))

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id)

    # The row's prepare takes away a co-author line, so the sign-in's comes after it.
    assert [
        (host, connection.id, connection.account_id)
        for (host, connection), _ in prepare_sandbox.await_args_list
    ] == [(sandbox, card.id, None), (sandbox, sign_in.id, current_run.account_id)]


async def test_a_call_as_an_agent_with_no_skills_gets_none(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    agent = await _create_agent(skills=[])

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id)

    _, manifest = sandbox.run_agent.await_args.args
    assert manifest.skills == ()


async def test_a_call_without_an_agent_gets_every_enabled_skill(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    await _install_skills()
    (await Skill.get(db_session(), "beta")).enabled = False

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    _, manifest = sandbox.run_agent.await_args.args
    assert manifest.skills == ("alpha",)


async def test_declared_plugin_choice_is_forwarded(druks_db, tmp_path, monkeypatch, current_run):
    agent = declare(prompt="dummy/agent.md", contract=DummyOutput, include_plugins=False)
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)

    await agent._run(workflow_id="wf-9")

    assert sandbox.run_agent.await_args.kwargs["include_plugins"] is False


async def test_an_instruction_without_mcp_resolves_no_server(
    druks_db, tmp_path, monkeypatch, current_run
):
    agent = declare(prompt="dummy/agent.md", contract=DummyOutput, include_mcp=False)
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    resolve = AsyncMock()
    monkeypatch.setattr(Workspace, "get_all_mcp_servers", resolve)

    await agent._run(workflow_id="wf-9")

    resolve.assert_not_awaited()
    assert sandbox.run_agent.await_args.kwargs["mcp_servers"] == ()


@pytest.mark.parametrize(("include_mcp", "include_apps"), [(False, False), (True, True)])
async def test_only_an_instruction_with_mcp_loads_the_apps_of_the_subscription(
    druks_db, tmp_path, monkeypatch, current_run, include_mcp, include_apps
):
    agent = declare(prompt="dummy/agent.md", contract=DummyOutput, include_mcp=include_mcp)
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    monkeypatch.setattr(Workspace, "get_all_mcp_servers", AsyncMock(return_value=((), [])))
    await (await InstallationSettings.get_or_create(druks_db)).update(include_apps=True)

    await agent._run(workflow_id="wf-9")

    assert sandbox.run_agent.await_args.kwargs["include_apps"] is include_apps


TRACKER_SERVER = McpServer(name="tracker", url="https://tracker.example/mcp")


async def test_a_call_as_an_agent_with_include_mcp_none_gets_the_servers_of_its_agent(
    druks_db, tmp_path, monkeypatch, current_run
):
    instruction = declare(prompt="dummy/agent.md", contract=DummyOutput, include_mcp=None)
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    resolve = AsyncMock(return_value=((TRACKER_SERVER,), []))
    monkeypatch.setattr(Workspace, "get_all_mcp_servers", resolve)
    agent = await _create_agent(skills=[], services=["github"])

    await instruction._run(workflow_id="wf-9", agent_id=agent.id)

    assert resolve.await_args.kwargs["services"] == ["github"]
    assert sandbox.run_agent.await_args.kwargs["mcp_servers"] == (TRACKER_SERVER,)


async def test_a_call_with_include_mcp_none_and_no_agent_resolves_no_server(
    druks_db, tmp_path, monkeypatch, current_run
):
    instruction = declare(prompt="dummy/agent.md", contract=DummyOutput, include_mcp=None)
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    resolve = AsyncMock()
    monkeypatch.setattr(Workspace, "get_all_mcp_servers", resolve)

    await instruction._run(workflow_id="wf-9")

    resolve.assert_not_awaited()
    assert sandbox.run_agent.await_args.kwargs["mcp_servers"] == ()


async def test_a_call_that_keeps_no_service_of_its_agent_keeps_its_browser(
    druks_db, tmp_path, monkeypatch, current_run, lent_browser
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    resolve = AsyncMock(return_value=((), []))
    monkeypatch.setattr(Workspace, "get_all_mcp_servers", resolve)
    agent = await _create_agent(skills=[], services=["github"])

    await BROWSER_INSTRUCTION._run(workflow_id="wf-9", agent_id=agent.id, agent_services=[])

    assert resolve.await_args.kwargs["services"] == []
    assert sandbox.run_agent.await_args.kwargs["mcp_servers"] == (BROWSER_SERVER,)


async def test_a_call_that_keeps_some_services_of_its_agent_gets_their_servers_and_its_browser(
    druks_db, tmp_path, monkeypatch, current_run, lent_browser
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    resolve = AsyncMock(return_value=((TRACKER_SERVER,), []))
    monkeypatch.setattr(Workspace, "get_all_mcp_servers", resolve)
    agent = await _create_agent(skills=[], services=["github"])
    # An enabled MCP server is a service of an agent too.
    agent.services = ["github", "tracker"]
    await db_session().flush()

    await BROWSER_INSTRUCTION._run(
        workflow_id="wf-9", agent_id=agent.id, agent_services=["tracker"]
    )

    assert resolve.await_args.kwargs["services"] == ["tracker"]
    assert sandbox.run_agent.await_args.kwargs["mcp_servers"] == (TRACKER_SERVER, BROWSER_SERVER)


async def test_a_call_that_keeps_a_service_that_its_agent_does_not_list_fails_before_its_box(
    druks_db, tmp_path, monkeypatch, current_run
):
    _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral", MagicMock(side_effect=AssertionError)
    )
    agent = await _create_agent(skills=[], services=["github"])

    with pytest.raises(FatalError, match="does not list: tracker. "):
        await DUMMY_INSTRUCTION._run(
            workflow_id="wf-9", agent_id=agent.id, agent_services=["github", "tracker"]
        )


async def test_a_call_with_no_agent_that_keeps_services_fails_before_its_box(
    druks_db, tmp_path, monkeypatch, current_run
):
    _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral", MagicMock(side_effect=AssertionError)
    )

    with pytest.raises(FatalError, match="the call has no saved agent"):
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9", agent_services=["github"])


async def test_an_instruction_holds_its_declared_service_secrets(
    druks_db, tmp_path, monkeypatch, current_run, declared_services
):
    class Acme(Service):
        host = "api.acme.test"

        class Settings(BaseModel):
            api_key: SecretStr

    class Spare(Service):
        required = False
        host = "api.spare.test"

        class Settings(BaseModel):
            api_key: SecretStr

    card = await connect_service("acme", identity={}, secrets={"api_key": "key-1"})
    agent = declare(
        prompt="dummy/agent.md",
        contract=DummyOutput,
        secrets=(Acme.fields.api_key, Spare.fields.api_key),
    )
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)

    await agent._run(workflow_id="wf-9")

    [identity] = await _identities("wf-9")
    refs = await db_session().scalars(
        select(SecretRef).where(
            SecretRef.identity_id == identity.id, SecretRef.name.like("%_api_key")
        )
    )
    # The optional service is not connected. Its secret stays out.
    [ref] = list(refs)
    assert (ref.name, ref.secret_id, ref.host) == ("acme_api_key", card.id, "api.acme.test")
    assert await ref.secret.issue_token(tuple(ref.resources), name=ref.name) == ("key-1", None)


async def test_an_instruction_sends_a_secret_to_the_host_that_the_card_names(
    druks_db, tmp_path, monkeypatch, current_run, declared_services
):
    class Acme(Service):
        host = "{region}.acme.test"

        class Settings(BaseModel):
            api_key: SecretStr
            region: str

    await connect_service("acme", identity={"region": "eu"}, secrets={"api_key": "key-1"})
    agent = declare(prompt="dummy/agent.md", contract=DummyOutput, secrets=(Acme.fields.api_key,))
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)

    await agent._run(workflow_id="wf-9")

    [identity] = await _identities("wf-9")
    ref = await db_session().scalar(
        select(SecretRef).where(
            SecretRef.identity_id == identity.id, SecretRef.name == "acme_api_key"
        )
    )
    assert ref.host == "eu.acme.test"


async def test_a_secret_of_the_instruction_and_of_the_call_is_one_entry_with_the_facts_of_its_card(
    druks_db, tmp_path, monkeypatch, current_run, declared_services
):
    class Acme(Service):
        host = "api.acme.test"

        class Settings(BaseModel):
            api_key: SecretStr
            account_id: str

    await connect_service("acme", identity={"account_id": "acct-7"}, secrets={"api_key": "key-1"})
    agent = declare(prompt="dummy/agent.md", contract=DummyOutput, secrets=(Acme.fields.api_key,))
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    boxes = []

    @asynccontextmanager
    async def ephemeral(self, *, idempotency_key=None, **given):
        boxes.append(given)
        yield sandbox

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)

    await agent._run(workflow_id="wf-9", secrets=(Acme.fields.api_key,))

    [given] = boxes
    assert given["secrets"]["acme_api_key"].auth_variable == "ACME_API_KEY"
    assert given["env"] == {"ACME_ACCOUNT_ID": "acct-7"}


async def test_a_warm_run_gives_each_instruction_a_box_with_its_own_secrets(
    druks_db, tmp_path, monkeypatch, current_run, declared_services
):
    class Acme(Service):
        host = "api.acme.test"

        class Settings(BaseModel):
            api_key: SecretStr

    class Spare(Service):
        host = "api.spare.test"

        class Settings(BaseModel):
            api_key: SecretStr

    class Paired(App):
        name = "paired"
        first = workflows.Instruction(
            prompt="dummy/agent.md", contract=DummyOutput, secrets=(Acme.fields.api_key,)
        )
        second = workflows.Instruction(
            prompt="dummy/agent.md", contract=DummyOutput, secrets=(Spare.fields.api_key,)
        )

    await connect_service("acme", identity={}, secrets={"api_key": "key-1"})
    await connect_service("spare", identity={}, secrets={"api_key": "key-2"})
    current_run.steps_reuse_sandbox = True
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    boxes = []
    released = []

    async def provision(self, *, secrets, **_given):
        boxes.append(set(secrets))
        return SimpleNamespace(id=f"host-{len(boxes)}", expires_at=None)

    async def release(self, *, host_id):
        released.append(host_id)

    @asynccontextmanager
    async def attach(self, *, host_id):
        yield sandbox

    monkeypatch.setattr("druks.sandbox.client.Client.provision", provision)
    monkeypatch.setattr("druks.sandbox.client.Client.release", release)
    monkeypatch.setattr("druks.sandbox.client.Client.attach", attach)

    await Paired.first._run(workflow_id="wf-9")
    await Paired.second._run(workflow_id="wf-9")

    assert boxes == [{"anthropic", "acme_api_key"}, {"anthropic", "spare_api_key"}]
    assert released == ["host-1"]


async def test_a_call_refuses_a_field_of_a_card_that_is_not_a_secret(declared_services):
    class Acme(Service):
        host = "api.acme.test"

        class Settings(BaseModel):
            api_key: SecretStr
            account_id: str

    agent = declare(prompt="dummy/agent.md", contract=DummyOutput)

    with pytest.raises(TypeError, match="Acme.fields.account_id is not a secret field"):
        await agent(secrets=(Acme.fields.account_id,))


async def test_a_call_refuses_a_sandbox_secret_with_no_host():
    agent = declare(prompt="dummy/agent.md", contract=DummyOutput)

    with pytest.raises(TypeError, match="The secret 'mailhost' has no host"):
        await agent(secrets=(SandboxSecret(name="mailhost", secret_id="vault-1"),))


async def test_an_instruction_holds_a_resource_secret_from_its_workspace(
    druks_db, tmp_path, monkeypatch, current_run, declared_services
):
    class Acme(Service):
        host = "api.acme.test"

        class Settings(BaseModel):
            api_token: SecretStr

        class Workers(Resource):
            async def get_token(self) -> tuple[str, None]:
                return f"{self.name}-token", None

    async def get_secrets(cls, subject):
        return await Acme.Workers("site").get_secrets()

    card = await connect_service("acme", identity={}, secrets={"api_token": "pasted"})
    monkeypatch.setattr(Workspace, "get_secrets", classmethod(get_secrets))
    agent = declare(prompt="dummy/agent.md", contract=DummyOutput)
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)

    await agent._run(workflow_id="wf-9")

    [identity] = await _identities("wf-9")
    [ref] = await db_session().scalars(
        select(SecretRef).where(
            SecretRef.identity_id == identity.id, SecretRef.name == "acme_api_token"
        )
    )
    assert (ref.secret_id, ref.resources, ref.host) == (card.id, ["workers/site"], "api.acme.test")
    assert await ref.secret.issue_token(tuple(ref.resources), name=ref.name) == ("site-token", None)


async def test_runner_comes_from_workflow_workspace_factory(
    druks_db, tmp_path, monkeypatch, current_run
):
    """The runner is an instance of ``workflow.workspace_class``. A workflow overrides it to
    decide what the agent runs in (a cloned repo, tokens, MCP). The agent runs through it,
    not a bare VM."""
    _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    box = MagicMock()
    box.id = "host-test"
    _patch_ephemeral(monkeypatch, box)  # the workspace below runs nothing on it

    class WorkflowWorkspace(Workspace):
        prepare = AsyncMock()
        run_agent = AsyncMock(
            return_value=make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id)
        )

    monkeypatch.setattr(current_run, "workspace_class", WorkflowWorkspace)

    result = await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert result == DummyOutput(ok=True)
    WorkflowWorkspace.prepare.assert_awaited_once()
    WorkflowWorkspace.run_agent.assert_awaited_once()
    assert WorkflowWorkspace.run_agent.await_args.kwargs["agent"] == DUMMY_INSTRUCTION.id


def test_get_loads_the_owning_app_before_it_reads_the_registry(monkeypatch, declared_apps):
    loaded = []

    def resolve_app(name):
        loaded.append(name)

        class Later(App):
            name = "later"
            writer = workflows.Instruction(prompt="dummy/agent.md", contract=DummyOutput)

    monkeypatch.setattr(workflows, "resolve_app", resolve_app)

    assert workflows.Instruction.get("later.writer").id == "later.writer"
    assert workflows.Instruction.get(DUMMY_INSTRUCTION.id) is DUMMY_INSTRUCTION
    assert loaded == ["later"]
    with pytest.raises(ObjectNotFound):
        workflows.Instruction.get("later.reader")


async def test_after_agent_hooks_answer_the_turn_and_their_call_runs_in_the_box_of_the_agent(
    druks_db, tmp_path, monkeypatch, current_run
):
    class CheckoutWorkspace(Workspace):
        prepare = AsyncMock()

    monkeypatch.setattr(current_run, "workspace_class", CheckoutWorkspace)
    hooked = declare(prompt="dummy/agent.md", contract=DummyOutput)
    seen = []

    @hooked.after_agent
    async def check(*, prompt, workspace):
        seen.append((prompt, workspace.host_id))
        nested = await DUMMY_INSTRUCTION()
        return f"The check says {nested.ok}."

    @hooked.after_agent
    async def stay_quiet(*, prompt, workspace):
        return None

    @hooked.after_agent
    async def nudge(*, prompt, workspace):
        return "Run the tests."

    warm = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    warm.record.id = "warm-host"
    answers = []

    async def run_agent(_harness, _manifest, *, agent, hooks, **_kwargs):
        if hooks:
            answers.append(await hooks["after_agent"]())
        return make_agent_result({"ok": True}, agent=agent)

    warm.run_agent = AsyncMock(side_effect=run_agent)

    @asynccontextmanager
    async def attach(*, host_id):
        yield warm

    monkeypatch.setattr(sandbox_client, "attach", attach)
    monkeypatch.setattr(sandbox_client, "ephemeral", MagicMock(side_effect=AssertionError))
    lease = AsyncMock(return_value="warm-host")
    monkeypatch.setattr(current_run, "_lease_host", lease)

    await hooked._run(workflow_id="wf-9")

    assert answers == [
        ClaudeHarness.get_after_agent_reply("The check says True.\n\nRun the tests.")
    ]
    assert seen == [("PROMPT:dummy/agent.md:repo=None", "warm-host")]
    lease.assert_awaited_once()
    calls = await AgentCall.list_for_run(db_session(), "wf-9")
    assert {(call.agent, call.sandbox_host_id) for call in calls} == {
        (hooked.id, "warm-host"),
        (DUMMY_INSTRUCTION.id, "warm-host"),
    }
    # Another clone would discard the changes of the hooked agent.
    CheckoutWorkspace.prepare.assert_awaited_once()


async def test_a_hook_whose_call_needs_a_secret_that_the_box_lacks_fails(
    druks_db, tmp_path, monkeypatch, current_run
):
    await installation_key()
    await SettingsOverride.set_agent_billing(druks_db, name=DUMMY_INSTRUCTION.id, billing="api_key")
    hooked = declare(prompt="dummy/agent.md", contract=DummyOutput)

    @hooked.after_agent
    async def check(*, prompt, workspace):
        await DUMMY_INSTRUCTION()

    box = _patch_runtime(monkeypatch, tmp_path, {"ok": True})

    async def run_hooked(_harness, _manifest, *, hooks, **_kwargs):
        await hooks["after_agent"]()

    box.run_agent = AsyncMock(side_effect=run_hooked)
    _patch_ephemeral(monkeypatch, box)

    with pytest.raises(WorkflowError, match="that sandbox lacks a secret of the call"):
        await hooked._run(workflow_id="wf-9")

    box.run_agent.assert_awaited_once()


async def test_ephemeral_acquisition_keys_idempotency_to_workflow_step(
    druks_db, tmp_path, monkeypatch, current_run
):
    """Without a warm context the runtime acquires a throwaway VM, keyed for
    idempotency to ``<workflow_id>:<step>:<identity>``."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    seen: list[str | None] = []

    @asynccontextmanager
    async def fake_ephemeral(self, *, idempotency_key=None, **_kwargs):
        seen.append(idempotency_key)
        yield sandbox

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", fake_ephemeral)

    result = await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert result == DummyOutput(ok=True)
    [identity] = await _identities("wf-9")
    assert seen == [f"wf-9:{DUMMY_INSTRUCTION.id}:{identity.id}"]


@pytest.mark.parametrize("billing", ["subscription", "api_key"])
async def test_running_call_visible_then_finished(
    druks_db, tmp_path, monkeypatch, current_run, billing
):
    """The AgentCall is RUNNING on its host while the agent runs. The live transcript then
    has a row to stream onto. The call finishes the row once the agent returns."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    await installation_key()
    await SettingsOverride.set_agent_billing(druks_db, name=DUMMY_INSTRUCTION.id, billing=billing)
    during: dict[str, object] = {}

    async def _run_agent(_harness, _manifest, *, call_id, **_kwargs):
        config = await get_config(
            db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
        )
        row = await AgentCall.get(db_session(), call_id)
        assert row.subscription_id == (config.subscription.id if config.subscription else None)
        assert row.api_key_id == (config.api_key.id if config.api_key else None)
        during["status"] = row.status
        during["host"] = row.sandbox_host_id
        return make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id)

    sandbox.run_agent = _run_agent
    _patch_ephemeral(monkeypatch, sandbox)

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert during == {"status": "running", "host": "host-test"}
    [call] = await AgentCall.list_for_run(db_session(), "wf-9")
    assert call.status == "succeeded"
    assert call.sandbox_host_id == "host-test"
    assert call.finished_at


@pytest.mark.parametrize(("left_on", "resumed"), [("host-test", True), ("host-gone", False)])
async def test_a_recovered_call_resumes_the_agent_its_box_still_runs(
    druks_db, tmp_path, monkeypatch, current_run, left_on, resumed
):
    """A RUNNING row from a stopped process names the call. On its box the attempt
    watches that agent under the same id. On another box it starts over and abandons
    the row."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    sandbox.resume_agent = AsyncMock(
        return_value=make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id)
    )
    _patch_ephemeral(monkeypatch, sandbox)
    config = await get_config(
        db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    await AgentCall.start(
        _step_engine(),
        call_id="call-left",
        run_id="wf-9",
        model=config.model,
        harness=config.harness,
        agent=DUMMY_INSTRUCTION.id,
        host_id=left_on,
        subscription_id=config.subscription.id,
        api_key_id=None,
    )

    assert await DUMMY_INSTRUCTION._run(workflow_id="wf-9") == DummyOutput(ok=True)

    calls = {call.id: call.status for call in await AgentCall.list_for_run(db_session(), "wf-9")}
    if resumed:
        assert calls == {"call-left": "succeeded"}
        assert sandbox.resume_agent.await_args.kwargs["call_id"] == "call-left"
        sandbox.run_agent.assert_not_awaited()
    else:
        assert calls.pop("call-left") == "abandoned"
        assert list(calls.values()) == ["succeeded"]
        sandbox.resume_agent.assert_not_awaited()


async def test_a_hook_of_a_resumed_agent_leaves_its_checkout_alone(
    druks_db, tmp_path, monkeypatch, current_run
):
    prepare = AsyncMock()
    monkeypatch.setattr(Workspace, "prepare", prepare)
    hooked = declare(prompt="dummy/agent.md", contract=DummyOutput)

    @hooked.after_agent
    async def check(*, prompt, workspace):
        await DUMMY_INSTRUCTION()

    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})

    async def resume_agent(_harness, *, agent, hooks, **_kwargs):
        await hooks["after_agent"]()
        return make_agent_result({"ok": True}, agent=agent)

    sandbox.resume_agent = AsyncMock(side_effect=resume_agent)
    _patch_ephemeral(monkeypatch, sandbox)
    config = await get_config(db_session(), agent_name=hooked.id, account_id=current_run.account_id)
    await AgentCall.start(
        _step_engine(),
        call_id="call-left",
        run_id="wf-9",
        model=config.model,
        harness=config.harness,
        agent=hooked.id,
        host_id="host-test",
        subscription_id=config.subscription.id,
        api_key_id=None,
    )

    await hooked._run(workflow_id="wf-9")

    sandbox.run_agent.assert_awaited_once()
    prepare.assert_not_awaited()


async def test_a_call_gets_the_prices_of_its_provider(druks_db, tmp_path, monkeypatch, current_run):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    config = await get_config(
        db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    provider = config.model.partition("/")[0]
    catalog = await ProviderCatalog.create(db_session(), provider, [], label=provider)
    prices = {"some-model": {"input": 1, "output": 2}}
    catalog.prices = prices

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert sandbox.run_agent.await_args.args[0].prices == prices


@pytest.mark.parametrize("has_session", [True, False])
async def test_a_later_call_continues_the_session_of_the_call_before_it(
    druks_db, tmp_path, monkeypatch, current_run, has_session
):
    """A later call of an instruction in a run is the next message of the session of the
    last call that finished. A call whose session Druks does not hold is not continued:
    the later call starts a session of its own."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    config = await get_config(
        db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    await AgentCall.start(
        _step_engine(),
        call_id="call-first",
        run_id="wf-9",
        model=config.model,
        harness=config.harness,
        agent=DUMMY_INSTRUCTION.id,
        host_id="host-gone",
        subscription_id=config.subscription.id,
        api_key_id=None,
    )
    await AgentCall.finish(
        _step_engine(),
        call_id="call-first",
        result=make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id),
    )
    session = tmp_path / "run-wf-9" / "call-first" / ClaudeHarness.session_filename
    if has_session:
        session.parent.mkdir(parents=True)
        session.write_text("")

    assert await DUMMY_INSTRUCTION._run(workflow_id="wf-9") == DummyOutput(ok=True)

    harness = sandbox.run_agent.await_args.args[0]
    assert harness.continued_session == (session if has_session else None)
    assert sandbox.run_agent.await_args.kwargs["prompt"] == "PROMPT:dummy/agent.md:repo=None"


async def test_the_attempt_after_a_stopped_retry_continues_the_session_that_the_limit_stopped(
    druks_db, tmp_path, monkeypatch, current_run
):
    """A stopped process left the retry after a usage limit running. The attempt after it
    continues the session of the call that the limit stopped."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    config = await get_config(
        db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    for call_id, error in [
        ("call-0", None),
        ("call-1", HarnessUsageLimitError("limit")),
        ("call-2", "running"),
    ]:
        await AgentCall.start(
            _step_engine(),
            call_id=call_id,
            run_id="wf-9",
            model=config.model,
            harness=config.harness,
            agent=DUMMY_INSTRUCTION.id,
            host_id="host-gone",
            subscription_id=config.subscription.id,
            api_key_id=None,
        )
        session = tmp_path / "run-wf-9" / call_id / ClaudeHarness.session_filename
        session.parent.mkdir(parents=True)
        session.write_text("")
        if error != "running":
            await AgentCall.finish(
                _step_engine(),
                call_id=call_id,
                result=make_agent_result(None, agent=DUMMY_INSTRUCTION.id, error=error),
            )

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", last_failure="limit")

    harness = sandbox.run_agent.await_args.args[0]
    assert harness.continued_session == (
        tmp_path / "run-wf-9" / "call-1" / ClaudeHarness.session_filename
    )
    assert sandbox.run_agent.await_args.kwargs["prompt"] == (
        f"PROMPT:dummy/agent.md:repo=None\n\n{USAGE_LIMIT_RETRY_PROMPT}"
    )


async def test_a_call_starts_a_session_when_the_harness_cannot_continue_the_saved_ones(
    druks_db, tmp_path, monkeypatch, current_run
):
    """The harness refuses the sessions of the run for the credential of the call, as Codex
    does for a session of another account. The retry after a usage limit starts a session,
    and its prompt does not say that the session holds the work so far."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    config = await get_config(
        db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    refused = []

    def can_continue(session, identity):
        refused.append((session, identity))
        return False

    monkeypatch.setattr(ClaudeHarness, "can_continue", can_continue)
    sessions = []
    for call_id, error in [("call-0", None), ("call-1", HarnessUsageLimitError("limit"))]:
        await AgentCall.start(
            _step_engine(),
            call_id=call_id,
            run_id="wf-9",
            model=config.model,
            harness=config.harness,
            agent=DUMMY_INSTRUCTION.id,
            host_id="host-gone",
            subscription_id=config.subscription.id,
            api_key_id=None,
        )
        sessions.append(tmp_path / "run-wf-9" / call_id / ClaudeHarness.session_filename)
        sessions[-1].parent.mkdir(parents=True)
        sessions[-1].write_text("")
        await AgentCall.finish(
            _step_engine(),
            call_id=call_id,
            result=make_agent_result(None, agent=DUMMY_INSTRUCTION.id, error=error),
        )

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9", last_failure="limit")

    assert refused == [(session, config.identity) for session in sessions]
    assert sandbox.run_agent.await_args.args[0].continued_session is None
    assert sandbox.run_agent.await_args.kwargs["prompt"] == (
        f"PROMPT:dummy/agent.md:repo=None\n\n{RETRY_PROMPT.format(failure='limit')}"
    )


async def test_provisioning_failure_records_no_call(druks_db, tmp_path, monkeypatch, current_run):
    """A failure before the agent starts, such as no VM capacity, records no agent call.
    The row exists only once the call has a host to run on."""
    _patch_runtime(monkeypatch, tmp_path, {"ok": True})

    @asynccontextmanager
    async def boom(self, *, idempotency_key=None, **_kwargs):
        raise RuntimeError("no capacity")
        yield  # pragma: no cover

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", boom)

    with pytest.raises(RuntimeError, match="no capacity"):
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert await AgentCall.list_for_run(db_session(), "wf-9") == []


async def test_crash_after_start_fails_the_call(druks_db, tmp_path, monkeypatch, current_run):
    """A raise after the call started (not a clean FAILED result) closes the
    row instead of leaving it dangling RUNNING."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})

    async def _boom(_harness, _manifest, **_kwargs):
        raise RuntimeError("kaboom")

    sandbox.run_agent = _boom
    _patch_ephemeral(monkeypatch, sandbox)

    with pytest.raises(RuntimeError, match="kaboom"):
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    [call] = await AgentCall.list_for_run(db_session(), "wf-9")
    assert call.status == "failed"
    assert "kaboom" in call.last_error


async def test_a_cancelled_call_fails_with_its_cost(druks_db, tmp_path, monkeypatch, current_run):
    """The host stops the agent of a cancelled step and writes what the agent cost. The
    call's row ends as failed, with that cost."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})

    async def _stopped(_harness, _manifest, **kwargs):
        write_cost(kwargs["artifact_dir"] / kwargs["call_id"], cost_usd=0.42)
        raise asyncio.CancelledError("Druks stopped claude: its step was cancelled.")

    sandbox.run_agent = _stopped
    _patch_ephemeral(monkeypatch, sandbox)

    with pytest.raises(asyncio.CancelledError):
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    [call] = await AgentCall.list_for_run(db_session(), "wf-9")
    assert call.status == "failed"
    assert call.cost_usd == 0.42
    assert call.last_error == "Druks stopped claude: its step was cancelled."


@pytest.mark.usefixtures("tmp_data_dir")
async def test_file_hydration_failure_fails_the_agent_call(
    druks_db, tmp_path, monkeypatch, current_run
):
    """A rejected output file closes the already-started call as failed."""
    current_run.app = "field_notes"
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"image": "shots/home.png"})
    sandbox.download = AsyncMock(
        side_effect=SandboxDownloadError("reported file is missing: shots/home.png")
    )
    _patch_ephemeral(monkeypatch, sandbox)

    with pytest.raises(SandboxDownloadError, match="missing"):
        await FILE_INSTRUCTION._run(workflow_id="wf-9")

    [call] = await AgentCall.list_for_run(db_session(), "wf-9")
    assert call.status == "failed"
    assert "missing" in call.last_error
    assert list((tmp_path / "files").iterdir()) == []


@pytest.mark.usefixtures("tmp_data_dir")
async def test_file_output_reaches_the_next_agents_input(
    druks_db,
    tmp_path,
    monkeypatch,
    current_run,
):
    """Call A's hydrated output reaches its artifact and call B as a fresh in-sandbox path."""
    current_run.app = "field_notes"
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    sandbox.run_agent = AsyncMock(
        side_effect=[
            make_agent_result({"image": "shots/home.png"}, agent=FILE_INSTRUCTION.id),
            make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id),
        ]
    )

    async def download(*, remote, local, workspace_root, max_bytes):
        local.write_bytes(b"image")

    sandbox.download = AsyncMock(side_effect=download)
    sandbox.upload_file = AsyncMock()
    _patch_ephemeral(monkeypatch, sandbox)
    prompt_contexts = []

    async def _template(name, *, repo):
        async def render_async(**context):
            prompt_contexts.append(context)
            return name

        return SimpleNamespace(render_async=render_async)

    monkeypatch.setattr(workflows, "get_template", _template)
    monkeypatch.setattr(
        FileOutput,
        "to_artifact",
        lambda self: {"kind": "markdown", "title": "Shot", "content": self.image.url},
    )

    produced = await FILE_INSTRUCTION._run(workflow_id="wf-9")
    consumed = await DUMMY_INSTRUCTION._run(workflow_id="wf-9", image=produced.image)

    assert consumed == DummyOutput(ok=True)
    assert prompt_contexts[1]["image"].endswith(f"/{produced.image.id}/{produced.image.name}")
    sandbox.upload_file.assert_awaited_once()
    calls = await AgentCall.list_for_run(db_session(), "wf-9")
    assert [call.status for call in calls] == ["succeeded", "succeeded"]
    artifact = (await db_session().scalars(select(workflows.Artifact))).one()
    content = (tmp_path / "run-wf-9" / artifact.agent_call_id / artifact.path).read_text()
    assert content == produced.image.url


async def test_a_carried_failure_is_raised_with_its_code(
    druks_db, tmp_path, monkeypatch, current_run
):
    """The sandbox captures a harness failure on the result. The call can then record its
    cost. The agent call raises that same error again. The row keeps the code that a retry
    decides on."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    overloaded = HarnessOverloadedError("claude exited with 1. API Error: 529 Overloaded.")

    async def _run_agent(_harness, _manifest, **_kwargs):
        return make_agent_result(None, agent=DUMMY_INSTRUCTION.id, error=overloaded)

    sandbox.run_agent = _run_agent
    _patch_ephemeral(monkeypatch, sandbox)

    with pytest.raises(HarnessOverloadedError) as raised:
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert raised.value is overloaded
    [call] = await AgentCall.list_for_run(db_session(), "wf-9")
    assert call.status == "failed"
    assert call.failure_code == "overloaded"
    assert call.last_error == (
        f"{DUMMY_INSTRUCTION.id}: HarnessOverloadedError: claude exited with 1. "
        "API Error: 529 Overloaded."
    )


async def test_body_level_overload_retries_as_separate_durable_attempts(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    failures = [
        HarnessOverloadedError("overloaded once"),
        HarnessOverloadedError("overloaded twice"),
    ]
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    sandbox.run_agent = AsyncMock(
        side_effect=[
            make_agent_result(None, agent=DUMMY_INSTRUCTION.id, error=failures[0]),
            make_agent_result(None, agent=DUMMY_INSTRUCTION.id, error=failures[1]),
            make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id),
        ]
    )
    _patch_ephemeral(monkeypatch, sandbox)
    monkeypatch.setattr(workflows.random, "uniform", MagicMock(side_effect=[0.95, 1.05]))
    current_run._reap_run = AsyncMock()
    checkpoints, sleep = _inline_agent_steps

    result = await DUMMY_INSTRUCTION()

    assert result == DummyOutput(ok=True)
    assert [awaited.args[0] for awaited in sleep.await_args_list] == [285.0, 945.0]
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}"
    ] * 3
    assert current_run._reap_run.await_count == 2
    calls = await AgentCall.list_for_run(db_session(), "wf-9")
    assert len(calls) == 3
    assert sum(call.status == "failed" for call in calls) == 2
    assert sum(call.status == "succeeded" for call in calls) == 1
    assert {call.failure_code for call in calls if call.status == "failed"} == {"overloaded"}
    assert current_run.journal.filter(DummyOutput) == [result]


async def test_body_level_first_byte_retries_immediately_then_reraises(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    failures = [HarnessFirstByteTimeoutError(f"wedged {attempt}") for attempt in range(3)]
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    sandbox.run_agent = AsyncMock(
        side_effect=[
            make_agent_result(None, agent=DUMMY_INSTRUCTION.id, error=failure)
            for failure in failures
        ]
    )
    _patch_ephemeral(monkeypatch, sandbox)
    monkeypatch.setattr(workflows.random, "uniform", lambda _low, _high: 1.0)
    current_run._reap_run = AsyncMock()
    _, sleep = _inline_agent_steps

    with pytest.raises(HarnessFirstByteTimeoutError) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is failures[-1]
    assert raised.value.code == "first_byte"
    assert [awaited.args[0] for awaited in sleep.await_args_list] == [0.0, 0.0]
    current_run._reap_run.assert_not_awaited()
    calls = await AgentCall.list_for_run(db_session(), "wf-9")
    assert len(calls) == 3
    assert all(call.status == "failed" for call in calls)


async def test_body_level_invalid_output_retries_once_then_reraises(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"unexpected": True})
    _patch_ephemeral(monkeypatch, sandbox)
    current_run._reap_run = AsyncMock()
    _, sleep = _inline_agent_steps

    with pytest.raises(HarnessInvalidOutputError) as raised:
        await DUMMY_INSTRUCTION()

    assert sandbox.run_agent.await_count == 2
    # Both attempts return the same payload. They fail with the same message.
    assert str(raised.value) in sandbox.run_agent.await_args.kwargs["prompt"]
    # A call with no ``step`` names its instruction.
    assert str(raised.value) == (
        "The agent of the instruction 'agent_probes.dummy' in the workflow 'test' gave an "
        "answer that does not fit its outputs: ok: Field required; unexpected: Extra inputs "
        "are not permitted (the agent gave true). The answer must fit these outputs. When a "
        "workflow fails with this reason, start it again, or make the prompt of the "
        "instruction 'agent_probes.dummy' ask for these outputs."
    )
    sleep.assert_awaited_once_with(0.0)
    current_run._reap_run.assert_not_awaited()
    calls = await AgentCall.list_for_run(db_session(), "wf-9")
    assert len(calls) == 2
    assert all(call.status == "failed" for call in calls)


async def test_the_retry_after_a_refused_result_continues_the_session_of_that_call(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    results = iter(
        [
            make_agent_result({"unexpected": True}, agent=DUMMY_INSTRUCTION.id),
            make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id),
        ]
    )

    async def run_agent(*_args, artifact_dir, call_id, **_kwargs):
        # The host downloads the session of a call however the call ends.
        session = artifact_dir / call_id / ClaudeHarness.session_filename
        session.parent.mkdir(parents=True)
        session.write_text("")
        return next(results)

    sandbox.run_agent = AsyncMock(side_effect=run_agent)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    refused, retry = sandbox.run_agent.await_args_list
    assert retry.args[0].continued_session == (
        refused.kwargs["artifact_dir"] / refused.kwargs["call_id"] / ClaudeHarness.session_filename
    )
    failure = (await AgentCall.get(db_session(), refused.kwargs["call_id"])).last_error
    assert retry.kwargs["prompt"] == (
        f"PROMPT:dummy/agent.md:repo=None\n\n{INVALID_OUTPUT_RETRY_PROMPT.format(failure=failure)}"
    )


def _patch_quota(monkeypatch, tmp_path, current_run, failures, *, now, scrapes=()):
    """An agent whose calls fail with ``failures`` in turn (None succeeds), on a clock that
    starts at ``now``. Each sleep of the run moves the clock on by its seconds. Each usage
    scrape that Druks takes of the Anthropic subscription of the run's account holds the
    next of ``scrapes``, the facts of a ``UsageScrape``. Return the sandbox and the clock."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    sandbox.run_agent = AsyncMock(
        side_effect=[
            make_agent_result(
                None if failure else {"ok": True}, agent=DUMMY_INSTRUCTION.id, error=failure
            )
            for failure in failures
        ]
    )
    _patch_ephemeral(monkeypatch, sandbox)
    clock = MagicMock()
    clock.now.return_value = now
    monkeypatch.setattr(workflows, "datetime", clock)
    next_scrapes = iter(scrapes)

    async def poll_usage(provider, session, subscription):
        await UsageScrape(
            provider="anthropic",
            account_id=subscription.account_id,
            scraped_at=clock.now.return_value,
            **next(next_scrapes),
        ).save(session)

    monkeypatch.setattr(AnthropicProvider, "poll_usage", poll_usage)

    async def sleep(seconds, **_kwargs):
        clock.now.return_value += timedelta(seconds=seconds)
        return False

    current_run.sleep = AsyncMock(side_effect=sleep)
    monkeypatch.setattr(workflows.random, "uniform", MagicMock(return_value=30.0))
    current_run._reap_run = AsyncMock()
    return sandbox, clock


def _exhausted(resets_at: datetime) -> dict:
    """A scrape in which the five-hour window of the account is exhausted until ``resets_at``."""
    return {"five_hour_percent_left": 0, "five_hour_resets_at": resets_at}


async def test_a_refused_call_waits_for_the_reset_that_a_new_scrape_gives(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    # The saved scrape is five minutes old. It shows no exhausted window.
    await UsageScrape(
        provider="anthropic",
        account_id=current_run.account_id,
        scraped_at=now - timedelta(minutes=5),
        five_hour_percent_left=16,
    ).save(druks_db)
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[_exhausted(now + timedelta(minutes=20))],
    )
    set_run_phase = AsyncMock()
    monkeypatch.setattr(workflows, "set_run_phase", set_run_phase)
    posts = []

    async def post_to_chat(workflow_id, name, post):
        posts.append((workflow_id, name, post))

    monkeypatch.setattr(workflows, "_post_to_chat", post_to_chat)
    current_run.conversation_id = "conversation-1"
    checkpoints, _sleep = _inline_agent_steps

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    # The run tells the minute after the reset, and sleeps the jitter longer.
    current_run.sleep.assert_awaited_once_with(
        21 * 60 + 30.0, label="waiting_for_quota", until="agents.quota"
    )
    [wait, resume] = posts
    assert (wait[:2], wait[2].func) == (("wf-9", "chat.report_quota_wait"), report_wait)
    # The chat reads the time in the timezone of the installation.
    assert "on 01 Aug at 12:21 CEST" in wait[2].keywords["body"]
    assert resume == ("wf-9", "chat.report_quota_resume", report_resume)
    set_run_phase.assert_any_await(
        "waiting_for_quota",
        ends_at=now + timedelta(minutes=21),
    )
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}",
        f"test.agent.{DUMMY_INSTRUCTION.id}.retry_wait",
        f"test.agent.{DUMMY_INSTRUCTION.id}",
    ]


async def _refuse_a_call_of_another_run(monkeypatch, session, current_run, clock) -> None:
    """The provider refused the call of another run five minutes ago, for a limit that
    resets in twenty minutes. The clock of the test is then the clock of the rows too."""
    now = clock.now.return_value
    monkeypatch.setattr(Base, "utc_now", staticmethod(lambda: clock.now.return_value))
    config = await get_config(
        session, agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    config.subscription.updated_at = now - timedelta(days=1)
    call = await seed_call(
        session,
        await seed_run(session, kind=Summarize.kind),
        "summarize",
        status="failed",
        model=config.model,
        subscription_id=config.subscription.id,
    )
    call.failure_code = HarnessUsageLimitError.code
    call.last_error = "You've hit your limit."
    call.finished_at = now - timedelta(minutes=5)
    await UsageScrape(
        provider="anthropic",
        account_id=current_run.account_id,
        scraped_at=now - timedelta(minutes=4),
        **_exhausted(now + timedelta(minutes=20)),
    ).save(session)


async def test_a_call_waits_with_no_sandbox_when_the_limit_just_refused_another_run(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [None],
        now=now,
        scrapes=[_exhausted(now + timedelta(minutes=20))],
    )
    await _refuse_a_call_of_another_run(monkeypatch, druks_db, current_run, clock)
    set_run_phase = AsyncMock()
    monkeypatch.setattr(workflows, "set_run_phase", set_run_phase)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    current_run.sleep.assert_awaited_once_with(
        21 * 60 + 30.0, label="waiting_for_quota", until="agents.quota"
    )
    # The call that ran is the only one, and it reads of no failed attempt.
    [call] = await AgentCall.list_for_run(druks_db, "wf-9")
    sandbox.run_agent.assert_awaited_once()
    assert sandbox.run_agent.await_args.kwargs["prompt"] == "PROMPT:dummy/agent.md:repo=None"
    set_run_phase.assert_any_await("waiting_for_quota", model=call.model)


async def test_a_call_runs_at_once_when_a_new_scrape_shows_room_after_the_refusal(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    _sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [None],
        now=datetime(2026, 8, 1, 10, tzinfo=UTC),
        scrapes=[{"five_hour_percent_left": 100}],
    )
    await _refuse_a_call_of_another_run(monkeypatch, druks_db, current_run, clock)
    checkpoints, _sleep = _inline_agent_steps

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    current_run.sleep.assert_not_awaited()
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}",
        f"test.agent.{DUMMY_INSTRUCTION.id}.retry_wait",
        f"test.agent.{DUMMY_INSTRUCTION.id}",
    ]


async def test_a_call_asks_the_provider_when_the_refusal_of_another_run_is_an_hour_old(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    # The limit resets in three hours. The provider can accept a call before that, because
    # the person can have bought more usage.
    sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [None],
        now=now,
        scrapes=[_exhausted(now + timedelta(hours=3)), _exhausted(now + timedelta(hours=3))],
    )
    await _refuse_a_call_of_another_run(monkeypatch, druks_db, current_run, clock)
    checkpoints, _sleep = _inline_agent_steps

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    # The run looks again after one hour. No call of the model ran in that hour.
    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [60 * 60]
    sandbox.run_agent.assert_awaited_once()
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}",
        f"test.agent.{DUMMY_INSTRUCTION.id}.retry_wait",
        f"test.agent.{DUMMY_INSTRUCTION.id}.wait_remaining",
        f"test.agent.{DUMMY_INSTRUCTION.id}",
    ]


async def test_a_call_in_a_step_runs_although_the_limit_refused_another_run(
    druks_db, tmp_path, monkeypatch, current_run, in_step
):
    """A call in a step cannot wait, so a wait before it would fail the step."""
    _sandbox, clock = _patch_quota(
        monkeypatch, tmp_path, current_run, [None], now=datetime(2026, 8, 1, 10, tzinfo=UTC)
    )
    await _refuse_a_call_of_another_run(monkeypatch, druks_db, current_run, clock)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)


async def test_a_call_on_a_warm_sandbox_runs_although_the_limit_refused_another_run(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    """A wait before the call would release the sandbox with the files of the run in it."""
    sandbox, clock = _patch_quota(
        monkeypatch, tmp_path, current_run, [None], now=datetime(2026, 8, 1, 10, tzinfo=UTC)
    )
    await _refuse_a_call_of_another_run(monkeypatch, druks_db, current_run, clock)
    current_run._host = sandbox

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    current_run.sleep.assert_not_awaited()


async def test_a_refused_call_takes_no_new_scrape_when_one_is_under_a_minute_old(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    reset = now + timedelta(minutes=40)
    await UsageScrape(
        provider="anthropic",
        account_id=current_run.account_id,
        scraped_at=now - timedelta(seconds=30),
        weeks=[{"percent_left": 0, "resets_at": reset.isoformat(), "model": None}],
        **_exhausted(now + timedelta(minutes=20)),
    ).save(druks_db)
    # The helper has no scrape to give, so a new scrape fails the test.
    _patch_quota(
        monkeypatch, tmp_path, current_run, [HarnessRateLimitError("quota"), None], now=now
    )

    await DUMMY_INSTRUCTION()

    assert current_run.sleep.await_args.args == (41 * 60 + 30.0,)


async def test_a_call_that_is_refused_again_after_its_wait_waits_again(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    failures = [HarnessUsageLimitError("limit"), HarnessUsageLimitError("limit"), None]
    scrapes = [_exhausted(now + timedelta(minutes=30)), _exhausted(now + timedelta(minutes=75))]
    sandbox, _clock = _patch_quota(
        monkeypatch, tmp_path, current_run, failures, now=now, scrapes=scrapes
    )

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [31 * 60 + 30.0, 45 * 60.0]
    assert sandbox.run_agent.await_count == 3


async def test_the_retry_after_a_usage_limit_continues_the_session_of_the_refused_call(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    sandbox, _clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessUsageLimitError("limit"), None],
        now=now,
        scrapes=[_exhausted(now + timedelta(minutes=30))],
    )
    outcomes = sandbox.run_agent.side_effect

    async def run_agent(*_args, artifact_dir, call_id, **_kwargs):
        # The host downloads the session of a call however the call ends.
        session = artifact_dir / call_id / ClaudeHarness.session_filename
        session.parent.mkdir(parents=True)
        session.write_text("")
        return next(outcomes)

    sandbox.run_agent.side_effect = run_agent

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    refused, retry = sandbox.run_agent.await_args_list
    assert refused.args[0].continued_session is None
    assert retry.args[0].continued_session == (
        refused.kwargs["artifact_dir"] / refused.kwargs["call_id"] / ClaudeHarness.session_filename
    )
    assert retry.kwargs["prompt"] == (
        f"PROMPT:dummy/agent.md:repo=None\n\n{USAGE_LIMIT_RETRY_PROMPT}"
    )


def _patch_stopped_call(monkeypatch, tmp_path, current_run, *, saves_session=True):
    """A call that a usage limit stops, then a call after the wait that succeeds. Each call
    leaves a session file when ``saves_session``. Return the sandbox and the order of what
    happens on the boxes."""
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    sandbox, _clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessUsageLimitError("limit"), None],
        now=now,
        scrapes=[_exhausted(now + timedelta(minutes=30))],
    )
    outcomes = sandbox.run_agent.side_effect
    order = []

    async def run_agent(*_args, artifact_dir, call_id, **_kwargs):
        if saves_session:
            session = artifact_dir / call_id / ClaudeHarness.session_filename
            session.parent.mkdir(parents=True)
            session.write_text("")
        order.append("agent")
        return next(outcomes)

    def save(*, local):
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"")
        order.append("save")

    sandbox.run_agent.side_effect = run_agent
    sandbox.download_work_files.side_effect = save
    sandbox.upload_work_files.side_effect = lambda *, local: order.append("put back")
    monkeypatch.setattr(
        Workspace, "prepare", AsyncMock(side_effect=lambda: order.append("prepare"))
    )
    return sandbox, order


@pytest.mark.parametrize(
    ("agent_folder", "work_root"), [("", "/root/work"), ("one", "/root/work/agents/one")]
)
async def test_the_call_after_a_usage_limit_gets_back_the_files_of_the_stopped_call(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps, agent_folder, work_root
):
    sandbox, order = _patch_stopped_call(monkeypatch, tmp_path, current_run)
    # In a box that agents share, the agent works in a folder of its own.
    sandbox.agent_folder = agent_folder

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    refused, retry = sandbox.run_agent.await_args_list
    archive = refused.kwargs["artifact_dir"] / refused.kwargs["call_id"] / "work.tar"
    sandbox.download_work_files.assert_awaited_once_with(local=archive)
    sandbox.upload_work_files.assert_awaited_once_with(local=archive)
    # The files are back before prepare() readies the new box.
    assert order == ["prepare", "agent", "save", "put back", "prepare", "agent"]
    # The prompt names the directory of the agent and the checkout there.
    files_back = USAGE_LIMIT_FILES_BACK_RETRY_PROMPT.format(work_root=work_root)
    assert retry.kwargs["prompt"] == f"PROMPT:dummy/agent.md:repo=None\n\n{files_back}"
    assert f"wrote in {work_root} are back" in files_back
    assert f"such as {work_root}/repo:" in files_back


async def test_the_call_after_a_usage_limit_runs_when_the_files_do_not_come_back(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps, caplog
):
    sandbox, _order = _patch_stopped_call(monkeypatch, tmp_path, current_run)
    sandbox.upload_work_files.side_effect = SandboxUploadError("tar into the work root exited 2")

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    refused, retry = sandbox.run_agent.await_args_list
    assert retry.kwargs["prompt"] == (
        f"PROMPT:dummy/agent.md:repo=None\n\n{USAGE_LIMIT_RETRY_PROMPT}"
    )
    assert (
        f"Druks could not put back the files of agent call {refused.kwargs['call_id']}: "
        "tar into the work root exited 2"
    ) in caplog.text


async def test_a_save_of_the_files_that_fails_keeps_the_usage_limit_of_the_call(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps, caplog
):
    sandbox, _order = _patch_stopped_call(monkeypatch, tmp_path, current_run)
    sandbox.download_work_files.side_effect = SandboxDownloadError("over the limit")

    # The call waits for the limit and runs again, as for any usage limit.
    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    refused, _retry = sandbox.run_agent.await_args_list
    assert (
        f"Druks kept no files of agent call {refused.kwargs['call_id']} for the call after its "
        "wait: over the limit"
    ) in caplog.text


async def test_a_call_after_a_usage_limit_that_starts_a_session_gets_no_files(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    sandbox, order = _patch_stopped_call(monkeypatch, tmp_path, current_run, saves_session=False)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    sandbox.upload_work_files.assert_not_awaited()
    assert order == ["prepare", "agent", "save", "prepare", "agent"]


@pytest.mark.usefixtures("in_step")
async def test_a_call_inside_a_step_that_a_usage_limit_stops_saves_no_files(
    druks_db, tmp_path, monkeypatch, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    sandbox.run_agent = AsyncMock(
        return_value=make_agent_result(
            None, agent=DUMMY_INSTRUCTION.id, error=HarnessUsageLimitError("limit")
        )
    )
    _patch_ephemeral(monkeypatch, sandbox)

    with pytest.raises(HarnessUsageLimitError):
        await DUMMY_INSTRUCTION()

    sandbox.download_work_files.assert_not_awaited()


async def test_a_wait_reads_the_usage_each_hour_and_tells_its_time_once(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    reset = now + timedelta(hours=2, minutes=30)
    # A provider gives a reset that differs a little in each scrape, before and after its
    # whole minute.
    scrapes = [
        _exhausted(reset - timedelta(seconds=0.6)),
        _exhausted(reset + timedelta(seconds=0.9)),
        _exhausted(reset + timedelta(seconds=1.6)),
    ]
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=scrapes,
    )
    posts = []

    async def post_to_chat(workflow_id, name, post):
        posts.append(name)

    monkeypatch.setattr(workflows, "_post_to_chat", post_to_chat)
    current_run.conversation_id = "conversation-1"
    checkpoints, _sleep = _inline_agent_steps

    await DUMMY_INSTRUCTION()

    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [60 * 60, 60 * 60, 31 * 60 + 30.0]
    assert posts == ["chat.report_quota_wait", "chat.report_quota_resume"]
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}",
        f"test.agent.{DUMMY_INSTRUCTION.id}.retry_wait",
        f"test.agent.{DUMMY_INSTRUCTION.id}.wait_remaining",
        f"test.agent.{DUMMY_INSTRUCTION.id}.wait_remaining",
        f"test.agent.{DUMMY_INSTRUCTION.id}",
    ]


async def test_a_wait_tells_the_time_again_when_a_later_scrape_changes_it(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    five_hours = _exhausted(now + timedelta(hours=1, minutes=30))
    week = {"percent_left": 0, "resets_at": (now + timedelta(hours=3)).isoformat(), "model": None}
    # The provider opens the week window before its reset. The five-hour window stays exhausted.
    scrapes = [
        {**five_hours, "weeks": [week]},
        {**five_hours, "weeks": [{**week, "percent_left": 40}]},
    ]
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=scrapes,
    )
    reports = []

    async def post_to_chat(workflow_id, name, post):
        if name == "chat.report_quota_wait":
            reports.append(post.keywords["body"])

    monkeypatch.setattr(workflows, "_post_to_chat", post_to_chat)
    current_run.conversation_id = "conversation-1"

    await DUMMY_INSTRUCTION()

    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [60 * 60, 31 * 60 + 30.0]
    [first, second] = reports
    assert "at 15:01 CEST" in first
    assert "at 13:31 CEST" in second


async def test_a_waiting_call_runs_when_a_later_scrape_shows_no_exhausted_window(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    scrapes = [_exhausted(now + timedelta(hours=3)), {"five_hour_percent_left": 60}]
    sandbox, _clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=scrapes,
    )

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    current_run.sleep.assert_awaited_once_with(
        60 * 60, label="waiting_for_quota", until="agents.quota"
    )
    assert sandbox.run_agent.await_count == 2


async def test_a_scrape_that_fails_during_a_wait_keeps_the_wait(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    scrapes = [
        _exhausted(now + timedelta(hours=1, minutes=30)),
        {"parse_ok": False, "error": "timeout"},
    ]
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=scrapes,
    )

    await DUMMY_INSTRUCTION()

    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [60 * 60, 31 * 60 + 30.0]


async def test_a_subscription_revoked_during_a_wait_keeps_the_wait(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[_exhausted(now + timedelta(hours=1, minutes=30))],
    )

    async def sleep(seconds, **_kwargs):
        clock.now.return_value += timedelta(seconds=seconds)
        if current_run.sleep.await_count == 1:
            # The subscription of the run ends in the first hour of the wait.
            subscription = await VaultSecret.lookup(
                db_session(),
                SecretKind.SUBSCRIPTION,
                Audience.provider("anthropic"),
                account_id=current_run.account_id,
            )
            await subscription.revoke("user")
        else:
            # The person connects it again before the wait is over.
            await connect_provider(
                AnthropicProvider, {"claudeAiOauth": {"accessToken": "test-token"}}
            )
        return False

    current_run.sleep = AsyncMock(side_effect=sleep)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [60 * 60, 31 * 60 + 30.0]
    assert sandbox.run_agent.await_count == 2


async def test_a_wait_of_more_than_six_hours_notifies_the_account_of_the_run(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    week = {"percent_left": 0, "resets_at": (now + timedelta(days=2)).isoformat(), "model": None}
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessUsageLimitError("limit"), None],
        now=now,
        scrapes=[{"weeks": [week]}, {"weeks": [{**week, "percent_left": 40}]}],
    )
    enqueue = AsyncMock()
    monkeypatch.setattr(workflows.DBOS, "enqueue_workflow_async", enqueue)
    account = await Account.get_default(druks_db)
    account.timezone = "Europe/Madrid"
    await druks_db.flush()

    await DUMMY_INSTRUCTION()

    [notification] = await druks_db.scalars(
        select(Notification).where(
            Notification.account_id == account.id, Notification.reason == "run.quota_wait"
        )
    )
    assert notification.run_id == "wf-9"
    assert "It continues on 03 Aug at 12:01 CEST." in notification.body
    enqueue.assert_awaited_once_with(
        workflows.NOTIFICATIONS_QUEUE, workflows.send_notification, notification.id
    )


@pytest.mark.parametrize(
    "scrape",
    [{"five_hour_percent_left": 60}, {"parse_ok": False, "error": "timeout"}],
    ids=["no_exhausted_window", "failed_scrape"],
)
async def test_a_refusal_that_no_scrape_explains_looks_again_and_runs_once_more(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps, scrape
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    failures = [HarnessRateLimitError(f"quota {attempt}") for attempt in range(2)]
    _patch_quota(monkeypatch, tmp_path, current_run, failures, now=now, scrapes=[scrape, scrape])
    checkpoints, _sleep = _inline_agent_steps

    with pytest.raises(HarnessRateLimitError) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is failures[-1]
    current_run.sleep.assert_awaited_once_with(
        5 * 60, label="waiting_for_quota", until="agents.quota"
    )
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}",
        f"test.agent.{DUMMY_INSTRUCTION.id}.retry_wait",
        f"test.agent.{DUMMY_INSTRUCTION.id}.wait_remaining",
        f"test.agent.{DUMMY_INSTRUCTION.id}",
        f"test.agent.{DUMMY_INSTRUCTION.id}.retry_wait",
    ]
    calls = await AgentCall.list_for_run(db_session(), "wf-9")
    assert [call.failure_code for call in calls] == ["rate_limited", "rate_limited"]


async def test_a_second_look_that_shows_an_exhausted_window_waits_for_its_reset(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    scrapes = [{"five_hour_percent_left": 1}, _exhausted(now + timedelta(hours=1))]
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=scrapes,
    )

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [5 * 60, 56 * 60 + 30.0]


async def test_a_wait_without_a_reset_shows_when_the_run_looks_again(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    scrape = {"five_hour_percent_left": 60}
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[scrape, scrape],
    )
    set_run_phase = AsyncMock()
    monkeypatch.setattr(workflows, "set_run_phase", set_run_phase)

    await DUMMY_INSTRUCTION()

    set_run_phase.assert_any_await("waiting_for_quota", ends_at=now + timedelta(minutes=5))


async def test_a_refused_call_on_a_subscription_without_usage_fails_at_once(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    # A setup token carries the inference scope only, so Druks reads no usage of it.
    await connect_provider(
        AnthropicProvider, {"claudeAiOauth": {"accessToken": "oat", "scopes": ["user:inference"]}}
    )
    sandbox, _clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessUsageLimitError("limit")],
        now=datetime(2026, 8, 1, 10, tzinfo=UTC),
    )

    with pytest.raises(HarnessUsageLimitError, match="Druks cannot read the usage"):
        await DUMMY_INSTRUCTION()

    current_run.sleep.assert_not_awaited()
    sandbox.run_agent.assert_awaited_once()


async def test_a_refused_call_on_an_api_key_waits_five_minutes_and_runs_once_more(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    await installation_key()
    await SettingsOverride.set_agent_billing(druks_db, name=DUMMY_INSTRUCTION.id, billing="api_key")
    failures = [HarnessRateLimitError(f"quota {attempt}") for attempt in range(2)]
    _patch_quota(
        monkeypatch, tmp_path, current_run, failures, now=datetime(2026, 8, 1, 10, tzinfo=UTC)
    )

    with pytest.raises(HarnessRateLimitError) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is failures[-1]
    current_run.sleep.assert_awaited_once_with(
        5 * 60, label="waiting_for_quota", until="agents.quota"
    )


def _refused_for_credit(*, has_work=False):
    """The result of a call that the provider refused because the credit of the API key is
    used up. ``has_work`` says that the agent used tokens before the refusal."""
    return make_agent_result(
        None,
        agent=DUMMY_INSTRUCTION.id,
        error=HarnessCreditError("Credit balance is too low"),
        cost_metadata={"provider": "anthropic", "input_tokens": 40} if has_work else None,
    )


async def _patch_credit(druks_db, monkeypatch, tmp_path, current_run, outcomes):
    """An agent that bills the API key of the installation. Its calls end with ``outcomes``
    in turn, and the wait for credit has no jitter. Return the sandbox and the clock, as
    ``_patch_quota`` does."""
    sandbox, clock = _patch_quota(
        monkeypatch, tmp_path, current_run, [], now=datetime(2026, 8, 1, 10, tzinfo=UTC)
    )

    async def sleep(*_args, **_kwargs):
        # The time of the wait passes in Redis too.
        await get_client().delete(*await get_client().keys("credit-hold:*"))
        return False

    current_run.sleep = AsyncMock(side_effect=sleep)
    monkeypatch.setattr(ModelCredit, "_check", AsyncMock(return_value=CreditAnswer.UNKNOWN))
    await installation_key()
    await SettingsOverride.set_agent_billing(druks_db, name=DUMMY_INSTRUCTION.id, billing="api_key")
    sandbox.run_agent = AsyncMock(side_effect=outcomes)
    monkeypatch.setattr(workflows.random, "uniform", MagicMock(return_value=0))
    return sandbox, clock


_SUCCEEDED = make_agent_result({"ok": True}, agent=DUMMY_INSTRUCTION.id)


async def test_a_call_on_a_key_with_no_credit_waits_and_runs_again_until_the_key_has_credit(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    outcomes = [_refused_for_credit(), _refused_for_credit(), _refused_for_credit(), _SUCCEEDED]
    await _patch_credit(druks_db, monkeypatch, tmp_path, current_run, outcomes)
    poll_usage = AsyncMock()
    monkeypatch.setattr(AnthropicProvider, "poll_usage", poll_usage)
    checkpoints, durable_sleep = _inline_agent_steps

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    # No reading says when a key has credit again, so each wait has the same length.
    assert (
        current_run.sleep.await_args_list
        == [call(60 * 60, label="waiting_for_credit", until="agents.quota")] * 3
    )
    poll_usage.assert_not_awaited()
    durable_sleep.assert_not_awaited()
    checkpoint = f"test.agent.{DUMMY_INSTRUCTION.id}"
    assert [options["name"] for options in checkpoints] == [
        *[checkpoint, "notifications.credit_wait"] * 3,
        checkpoint,
    ]


async def test_a_call_waits_with_no_sandbox_when_the_key_just_had_no_credit_for_another_run(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    sandbox, _clock = await _patch_credit(
        druks_db, monkeypatch, tmp_path, current_run, [_SUCCEEDED]
    )
    config = await get_config(
        druks_db, agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    await ModelCredit(config.api_key, config.model).hold_calls()

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    # The call waits for the end of the hold. It is the only one of the run, and it reads of
    # no failed attempt.
    [wait] = current_run.sleep.await_args_list
    assert 59 * 60 < wait.args[0] <= 60 * 60
    sandbox.run_agent.assert_awaited_once()
    assert sandbox.run_agent.await_args.kwargs["prompt"] == "PROMPT:dummy/agent.md:repo=None"


async def test_used_up_credit_on_a_subscription_fails_the_call(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    failure = HarnessCreditError("Credit balance is too low")
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [failure],
        now=datetime(2026, 8, 1, 10, tzinfo=UTC),
    )

    with pytest.raises(HarnessCreditError) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is failure
    current_run.sleep.assert_not_awaited()


async def test_no_call_continues_a_refusal_for_credit_before_the_agent_worked(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    outcomes = iter([_refused_for_credit(), _refused_for_credit(), _SUCCEEDED])
    sandbox, _clock = await _patch_credit(druks_db, monkeypatch, tmp_path, current_run, [])

    async def run_agent(*_args, artifact_dir, call_id, **_kwargs):
        # The host downloads the session of a call however the call ends.
        session = artifact_dir / call_id / ClaudeHarness.session_filename
        session.parent.mkdir(parents=True)
        session.write_text("")
        return next(outcomes)

    sandbox.run_agent.side_effect = run_agent

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    attempts = sandbox.run_agent.await_args_list
    assert [attempt.args[0].continued_session for attempt in attempts] == [None, None, None]
    sandbox.download_work_files.assert_not_awaited()
    sandbox.upload_work_files.assert_not_awaited()


async def test_the_retry_after_used_up_credit_continues_the_session_of_the_refused_call(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    outcomes = iter([_refused_for_credit(has_work=True), _SUCCEEDED])
    sandbox, _clock = await _patch_credit(druks_db, monkeypatch, tmp_path, current_run, [])

    async def run_agent(*_args, artifact_dir, call_id, **_kwargs):
        session = artifact_dir / call_id / ClaudeHarness.session_filename
        session.parent.mkdir(parents=True)
        session.write_text("")
        return next(outcomes)

    sandbox.run_agent.side_effect = run_agent

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    refused, retry = sandbox.run_agent.await_args_list
    assert retry.args[0].continued_session == (
        refused.kwargs["artifact_dir"] / refused.kwargs["call_id"] / ClaudeHarness.session_filename
    )
    # The agent left no file of its own on the box, so the retry gets none back.
    prompt = f"PROMPT:dummy/agent.md:repo=None\n\n{USAGE_LIMIT_RETRY_PROMPT}"
    assert retry.kwargs["prompt"] == prompt


async def test_refusals_for_credit_continue_the_last_work_and_keep_its_files(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    # The agent works in the first and the third call. The second call does no work.
    outcomes = iter(
        [
            _refused_for_credit(has_work=True),
            _refused_for_credit(),
            _refused_for_credit(has_work=True),
            _SUCCEEDED,
        ]
    )
    sandbox, _clock = await _patch_credit(druks_db, monkeypatch, tmp_path, current_run, [])

    async def run_agent(*_args, artifact_dir, call_id, **_kwargs):
        # The calls of a run have an order by their whole seconds, and the test is faster.
        agent_call = await AgentCall.get(db_session(), call_id)
        agent_call.created_at += timedelta(minutes=sandbox.run_agent.await_count)
        await db_session().flush()
        session = artifact_dir / call_id / ClaudeHarness.session_filename
        session.parent.mkdir(parents=True)
        session.write_text("")
        return next(outcomes)

    def save(*, local):
        local.write_bytes(b"the files of the agent")

    sandbox.run_agent.side_effect = run_agent
    sandbox.download_work_files.side_effect = save

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    first, second, third, fourth = sandbox.run_agent.await_args_list
    first_dir = first.kwargs["artifact_dir"] / first.kwargs["call_id"]
    third_dir = third.kwargs["artifact_dir"] / third.kwargs["call_id"]
    # The second call added only a prompt to its session, so no call continues it.
    assert [attempt.args[0].continued_session for attempt in (first, second, third, fourth)] == [
        None,
        first_dir / ClaudeHarness.session_filename,
        first_dir / ClaudeHarness.session_filename,
        third_dir / ClaudeHarness.session_filename,
    ]
    files_back = USAGE_LIMIT_FILES_BACK_RETRY_PROMPT.format(work_root=sandbox.work_root)
    retry_prompt = f"PROMPT:dummy/agent.md:repo=None\n\n{files_back}"
    assert [attempt.kwargs["prompt"] for attempt in (second, third, fourth)] == [retry_prompt] * 3
    assert sandbox.upload_work_files.await_args_list == [
        call(local=first_dir / "work.tar"),
        call(local=first_dir / "work.tar"),
        call(local=third_dir / "work.tar"),
    ]
    assert sandbox.download_work_files.await_count == 2


async def test_a_wait_for_credit_tells_each_admin_and_the_chat_once(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    outcomes = [_refused_for_credit(), _refused_for_credit(), _SUCCEEDED]
    sandbox, _clock = await _patch_credit(druks_db, monkeypatch, tmp_path, current_run, outcomes)
    accounts = []
    for email, role in [("ana@example.com", Role.ADMIN), ("cy@example.com", Role.MEMBER)]:
        account = await Account.get_or_create(druks_db, email)
        account.role = role
        accounts.append(account)
    # A member started the run, from a chat that the member still reads.
    admin, member = accounts
    (await druks_db.get(Run, "wf-9")).account_id = member.id
    await druks_db.flush()
    current_run.account, current_run.account_id = member, member.id
    current_run.conversation_id = "conversation-1"
    posts = []

    async def post_to_chat(workflow_id, name, post):
        posts.append((name, post, sandbox.run_agent.await_count))

    monkeypatch.setattr(workflows, "_post_to_chat", post_to_chat)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    notifications = list(
        await druks_db.scalars(select(Notification).where(Notification.reason == "run.credit_wait"))
    )
    admins = await Account.list_admins(druks_db)
    assert admin in admins and member not in admins
    assert sorted(notification.account_id for notification in notifications) == sorted(
        account.id for account in admins
    )
    for notification in notifications:
        assert notification.run_id == "wf-9"
        assert "The credit of the Anthropic API key is used up" in notification.body
    queued = await druks_db.scalars(
        select(workflow_status.c.workflow_uuid).where(
            workflow_status.c.workflow_uuid.startswith(f"{SEND_WORKFLOW}:")
        )
    )
    assert sorted(queued) == sorted(
        f"{SEND_WORKFLOW}:{notification.id}" for notification in notifications
    )
    # The chat gets the wait after the first refusal, and the end only after the call that
    # succeeded.
    [wait, resume] = posts
    assert (wait[0], wait[1].func, wait[1].keywords, wait[2]) == (
        "chat.report_credit_wait",
        report_wait,
        {"body": CREDIT_WAIT_MESSAGE},
        1,
    )
    assert resume == ("chat.report_credit_resume", report_resume, 3)


async def test_the_runs_that_wait_on_one_key_give_one_notice(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    outcomes = [_refused_for_credit(), _SUCCEEDED] * 3
    await _patch_credit(druks_db, monkeypatch, tmp_path, current_run, outcomes)
    notices = select(func.count()).where(Notification.reason == "run.credit_wait")
    admins = await Account.list_admins(druks_db)

    await DUMMY_INSTRUCTION()
    await DUMMY_INSTRUCTION()
    assert await druks_db.scalar(notices) == len(admins)

    # No run waited on the key for an hour, so the next refusal is news.
    await get_client().delete(*await get_client().keys("notifications:credit-wait:*"))
    await DUMMY_INSTRUCTION()
    assert await druks_db.scalar(notices) == 2 * len(admins)


async def test_transient_failures_before_a_wait_for_credit_do_not_count_after_it(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    def overloaded():
        return make_agent_result(
            None, agent=DUMMY_INSTRUCTION.id, error=HarnessOverloadedError("overloaded")
        )

    # An overloaded provider gets two retries. The four failures here are more than one
    # call can have without the wait between them.
    outcomes = [overloaded(), overloaded(), _refused_for_credit(), overloaded(), overloaded()]
    sandbox, _clock = await _patch_credit(
        druks_db, monkeypatch, tmp_path, current_run, [*outcomes, _SUCCEEDED]
    )

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    assert sandbox.run_agent.await_count == 6
    current_run.sleep.assert_awaited_once()


async def test_a_new_key_runs_the_call_and_tells_again_when_it_has_no_credit(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    sandbox, clock = await _patch_credit(
        druks_db,
        monkeypatch,
        tmp_path,
        current_run,
        [_refused_for_credit(), _refused_for_credit(), _refused_for_credit(), _SUCCEEDED],
    )
    monkeypatch.setattr(Base, "utc_now", staticmethod(lambda: clock.now.return_value))
    current_run.conversation_id = "conversation-1"
    post_to_chat = AsyncMock()
    monkeypatch.setattr(workflows, "_post_to_chat", post_to_chat)
    keys = []

    @asynccontextmanager
    async def ephemeral(self, *, secrets, **_kwargs):
        keys.append(secrets["anthropic"].value)
        yield sandbox

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)

    async def replace_the_key_in_the_sleep(*_args, **_kwargs):
        # A new key wakes the run.
        clock.now.return_value += timedelta(minutes=10)
        await VaultSecret.paste(
            db_session(),
            Audience.provider("anthropic"),
            "second-key",
            pasted_by=await Account.get_default(db_session()),
        )
        return True

    current_run.sleep = AsyncMock(side_effect=replace_the_key_in_the_sleep)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    assert keys == ["test-key", *["second-key"] * 3]
    assert current_run.sleep.await_count == 3
    # The first two waits are on two keys. The third is on the second key again.
    assert [post.kwargs["name"] for post in post_to_chat.await_args_list] == [
        "chat.report_credit_wait",
        "chat.report_credit_wait",
        "chat.report_credit_resume",
    ]
    notices = select(func.count()).where(Notification.reason == "run.credit_wait")
    assert await druks_db.scalar(notices) == 2 * len(await Account.list_admins(druks_db))


async def test_a_quota_wait_as_an_agent_reads_the_agents_model(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    failures = [HarnessRateLimitError("quota"), None]
    _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        failures,
        now=now,
        scrapes=[_exhausted(now + timedelta(hours=1))],
    )
    waits = []

    async def wait_out_quota(self, workflow, wait, agent_id, checkpoint):
        waits.append(wait)
        return True

    monkeypatch.setattr(workflows.Instruction, "_wait_out_quota", wait_out_quota)
    agent = await _create_agent(skills=[])

    await DUMMY_INSTRUCTION(agent_id=agent.id)

    [wait] = waits
    assert wait["model"] == "anthropic/claude-sonnet-4-6"


def _wake_the_first_sleep(current_run, clock, *, after_seconds):
    """The first sleep of the run ends early, ``after_seconds`` in, with a wake."""

    async def sleep(seconds, **_kwargs):
        is_first = current_run.sleep.await_count == 1
        clock.now.return_value += timedelta(seconds=after_seconds if is_first else seconds)
        return is_first

    current_run.sleep = AsyncMock(side_effect=sleep)


@pytest.mark.parametrize("has_agent", [False, True], ids=["instruction", "agent"])
async def test_a_quota_wait_woken_without_a_switch_waits_out_its_reset(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps, has_agent
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    scrape = _exhausted(now + timedelta(hours=1))
    sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[scrape, scrape],
    )
    _wake_the_first_sleep(current_run, clock, after_seconds=10 * 60)
    agent_id = (await _create_agent(skills=[])).id if has_agent else None

    assert await DUMMY_INSTRUCTION(agent_id=agent_id) == DummyOutput(ok=True)

    assert current_run.sleep.await_count == 2
    assert current_run.sleep.await_args.args == (51 * 60 + 30.0,)
    assert sandbox.run_agent.await_count == 2


async def test_a_wait_without_a_reset_woken_without_a_switch_waits_out_its_five_minutes(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    scrape = {"five_hour_percent_left": 60}
    _sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[scrape, scrape],
    )
    _wake_the_first_sleep(current_run, clock, after_seconds=10)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [5 * 60, 290.0]


async def test_a_wake_after_the_reset_keeps_the_time_of_a_scrape_from_before_it(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    reset = now + timedelta(minutes=20)
    _sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[_exhausted(reset)],
    )

    async def sleep(seconds, **_kwargs):
        if current_run.sleep.await_count > 1:
            clock.now.return_value += timedelta(seconds=seconds)
            return False
        # Another run takes a scrape ten seconds before the reset. A wake comes ten seconds
        # after the reset. The helper has no scrape to give, so a new scrape fails the test.
        await UsageScrape(
            provider="anthropic",
            account_id=current_run.account_id,
            scraped_at=reset - timedelta(seconds=10),
            **_exhausted(reset),
        ).save(db_session())
        clock.now.return_value = reset + timedelta(seconds=10)
        return True

    current_run.sleep = AsyncMock(side_effect=sleep)

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    # The run still waits for the minute after the reset.
    slept = [awaited.args[0] for awaited in current_run.sleep.await_args_list]
    assert slept == [21 * 60 + 30.0, 50 + 30.0]


async def test_a_switched_account_runs_the_call_at_once(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    sandbox, _clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[_exhausted(now + timedelta(hours=1))],
    )

    async def switch_in_the_sleep(*_args, **_kwargs):
        # The run's account connects another Claude account in place of the limited one.
        await VaultSecret.store(
            db_session(),
            SecretKind.SUBSCRIPTION,
            Audience.provider("anthropic"),
            account_id=current_run.account_id,
            secrets={"claudeAiOauth": {"accessToken": "second@example.com"}},
            identity={"email": "second@example.com"},
        )
        return True

    current_run.sleep = AsyncMock(side_effect=switch_in_the_sleep)
    checkpoints, _sleep = _inline_agent_steps

    assert await DUMMY_INSTRUCTION() == DummyOutput(ok=True)

    current_run.sleep.assert_awaited_once()
    assert sandbox.run_agent.await_count == 2
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}",
        f"test.agent.{DUMMY_INSTRUCTION.id}.retry_wait",
        f"test.agent.{DUMMY_INSTRUCTION.id}.wait_remaining",
        f"test.agent.{DUMMY_INSTRUCTION.id}",
    ]


async def test_a_call_with_a_step_names_its_three_checkpoints_after_the_step(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    now = datetime(2026, 8, 1, 10, tzinfo=UTC)
    scrape = _exhausted(now + timedelta(hours=1))
    _sandbox, clock = _patch_quota(
        monkeypatch,
        tmp_path,
        current_run,
        [HarnessRateLimitError("quota"), None],
        now=now,
        scrapes=[scrape, scrape],
    )
    # The first sleep ends early, so the call reads how long it still waits.
    _wake_the_first_sleep(current_run, clock, after_seconds=10 * 60)
    checkpoints, _sleep = _inline_agent_steps

    await DUMMY_INSTRUCTION(step="enrich")

    assert [options["name"] for options in checkpoints] == [
        "test.step.enrich",
        "test.step.enrich.retry_wait",
        "test.step.enrich.wait_remaining",
        "test.step.enrich",
    ]


@pytest.mark.usefixtures("in_step")
async def test_a_call_with_a_step_inside_a_step_is_refused_before_the_agent_runs(
    monkeypatch, tmp_path, current_run
):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})

    with pytest.raises(
        workflows.WorkflowError, match="The @step around the call is its checkpoint"
    ):
        await DUMMY_INSTRUCTION(step="enrich")

    sandbox.run_agent.assert_not_awaited()


@pytest.mark.parametrize("error_class", [HarnessError, HarnessAuthError])
async def test_body_level_never_retry_errors_run_once(
    error_class, druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    failure = error_class("terminal")
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    sandbox.run_agent = AsyncMock(
        return_value=make_agent_result(None, agent=DUMMY_INSTRUCTION.id, error=failure)
    )
    _patch_ephemeral(monkeypatch, sandbox)
    current_run._reap_run = AsyncMock()
    checkpoints, sleep = _inline_agent_steps

    with pytest.raises(error_class) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is failure
    assert failure.retry is Retry.NEVER
    assert [options["name"] for options in checkpoints] == [f"test.agent.{DUMMY_INSTRUCTION.id}"]
    sleep.assert_not_awaited()
    current_run._reap_run.assert_not_awaited()
    sandbox.run_agent.assert_awaited_once()
    assert len(await AgentCall.list_for_run(db_session(), "wf-9")) == 1


@pytest.mark.usefixtures("in_step")
async def test_in_step_transient_retry_uses_asyncio_sleep(monkeypatch, current_run):
    last_failures = []

    async def run_agent(_self, *, last_failure, **_context):
        last_failures.append(last_failure)
        if len(last_failures) == 1:
            raise HarnessOverloadedError("overloaded")
        return DummyOutput(ok=True)

    monkeypatch.setattr(workflows.Instruction, "_run", run_agent)
    monkeypatch.setattr(workflows.random, "uniform", lambda _low, _high: 1.0)
    memory_sleep = AsyncMock()
    durable_sleep = AsyncMock()
    monkeypatch.setattr(workflows.asyncio, "sleep", memory_sleep)
    monkeypatch.setattr(workflows.DBOS, "sleep_async", durable_sleep)

    result = await DUMMY_INSTRUCTION()

    assert result == DummyOutput(ok=True)
    assert last_failures == ["", "overloaded"]
    memory_sleep.assert_awaited_once_with(HarnessOverloadedError.retry_delays[0])
    durable_sleep.assert_not_awaited()


@pytest.mark.usefixtures("in_step")
@pytest.mark.parametrize("error_class", [HarnessRateLimitError, HarnessCreditError])
async def test_in_step_wait_errors_fail_without_sleeping(monkeypatch, current_run, error_class):
    failure = error_class("refused")

    async def run_agent(_self, **_context):
        raise failure

    monkeypatch.setattr(workflows.Instruction, "_run", run_agent)
    memory_sleep = AsyncMock()
    durable_sleep = AsyncMock()
    monkeypatch.setattr(workflows.asyncio, "sleep", memory_sleep)
    monkeypatch.setattr(workflows.DBOS, "sleep_async", durable_sleep)

    with pytest.raises(error_class) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is failure
    memory_sleep.assert_not_awaited()
    durable_sleep.assert_not_awaited()


def _flaky_ephemeral(*, sandbox, keys, failures):
    """An ephemeral() that raises each error in ``failures`` in turn, then yields
    ``sandbox``. Each attempt adds its idempotency key to ``keys``."""
    pending = iter(failures)

    @asynccontextmanager
    async def ephemeral(self, *, idempotency_key=None, **_kwargs):
        keys.append(idempotency_key)
        if failure := next(pending, None):
            raise failure
        yield sandbox

    return ephemeral


async def test_provisioning_failure_recovers_through_durable_retry(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    """The body-level durable path retries a transient provisioning failure at acquire
    time, with backoff. A later attempt succeeds. Each attempt presents a fresh identity,
    so a fresh ephemeral key."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    keys: list[str | None] = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _flaky_ephemeral(
            sandbox=sandbox,
            keys=keys,
            failures=[HarnessSandboxProvisioningError("exe.dev create timed out")],
        ),
    )
    monkeypatch.setattr(workflows.random, "uniform", lambda _low, _high: 1.0)
    current_run._reap_run = AsyncMock()
    checkpoints, sleep = _inline_agent_steps

    result = await DUMMY_INSTRUCTION()

    assert result == DummyOutput(ok=True)
    # First delay off the schedule HarnessSandboxProvisioningError inherits (60, 300).
    assert [awaited.args[0] for awaited in sleep.await_args_list] == [60.0]
    # Each attempt re-enters _run and asks for a fresh box under a fresh identity.
    first, second = await _identities("wf-9")
    assert keys == [
        f"wf-9:{DUMMY_INSTRUCTION.id}:{first.id}",
        f"wf-9:{DUMMY_INSTRUCTION.id}:{second.id}",
    ]
    # A 60s wait is under the reap-before threshold. The run reaps nothing between
    # attempts. It never acquired a VM.
    current_run._reap_run.assert_not_awaited()
    # Both attempts are separate durable steps under the agent's step name.
    assert [options["name"] for options in checkpoints] == [
        f"test.agent.{DUMMY_INSTRUCTION.id}"
    ] * 2


@pytest.mark.usefixtures("in_step")
async def test_provisioning_failure_recovers_in_step_retry(
    druks_db, tmp_path, monkeypatch, current_run
):
    """An agent invoked inside an enclosing @step retries the same transient
    provisioning failure in memory (plain asyncio.sleep, no durable sleep) and
    recovers, with a fresh identity and key per attempt."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    keys: list[str | None] = []
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _flaky_ephemeral(
            sandbox=sandbox,
            keys=keys,
            failures=[HarnessSandboxProvisioningError("exe.dev create timed out")],
        ),
    )
    monkeypatch.setattr(workflows.random, "uniform", lambda _low, _high: 1.0)
    memory_sleep = AsyncMock()
    durable_sleep = AsyncMock()
    monkeypatch.setattr(workflows.asyncio, "sleep", memory_sleep)
    monkeypatch.setattr(workflows.DBOS, "sleep_async", durable_sleep)

    result = await DUMMY_INSTRUCTION()

    assert result == DummyOutput(ok=True)
    memory_sleep.assert_awaited_once_with(HarnessSandboxProvisioningError.retry_delays[0])
    durable_sleep.assert_not_awaited()
    first, second = await _identities("wf-9")
    assert keys == [
        f"wf-9:{DUMMY_INSTRUCTION.id}:{first.id}",
        f"wf-9:{DUMMY_INSTRUCTION.id}:{second.id}",
    ]


async def test_reused_host_retry_presents_a_stable_idempotency_key(monkeypatch, current_run):
    """A warm workflow that reuses its sandbox provisions the host again with an unchanged
    idempotency key. An ambiguous create timeout then resolves to the existing host. It
    never leaks a duplicate."""
    current_run.steps_reuse_sandbox = True
    keys: list[str | None] = []
    host = MagicMock()
    host.id = "warm-host"
    host.expires_at = None

    async def fake_provision(self, *, idempotency_key=None, **_kwargs):
        keys.append(idempotency_key)
        if len(keys) == 1:
            raise HarnessSandboxProvisioningError("provider slow")
        return host

    monkeypatch.setattr("druks.sandbox.client.Client.provision", fake_provision)

    config = SimpleNamespace(secrets={}, secret_refs=[], secrets_hash="")
    with pytest.raises(HarnessSandboxProvisioningError):
        await current_run._lease_host(config=config, refs=[], env={})
    host_id = await current_run._lease_host(config=config, refs=[], env={})

    assert host_id == "warm-host"
    assert keys == ["wf-9:workflow", "wf-9:workflow"]


async def test_provisioning_failure_exhausts_retries_with_classified_code(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps
):
    """When the transient provisioning retries run out, the error still carries
    ``code=sandbox_provisioning``. The classification reaches the failure record of the
    run. The code never falls back to empty."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    failures = [HarnessSandboxProvisioningError(f"provider down {i}") for i in range(3)]
    monkeypatch.setattr(
        "druks.sandbox.client.Client.ephemeral",
        _flaky_ephemeral(sandbox=sandbox, keys=[], failures=failures),
    )
    monkeypatch.setattr(workflows.random, "uniform", lambda _low, _high: 1.0)
    current_run._reap_run = AsyncMock()
    _, sleep = _inline_agent_steps

    with pytest.raises(HarnessSandboxProvisioningError) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is failures[-1]
    assert raised.value.code == "sandbox_provisioning"
    # One sleep per inherited delay. Past the schedule, the failure stands.
    assert [awaited.args[0] for awaited in sleep.await_args_list] == [60.0, 300.0]
    # The 300s wait is over the reap-before threshold. The run reaps once.
    assert current_run._reap_run.await_count == 1


async def test_api_key_billing_hands_claude_a_placeholder(
    druks_db, tmp_path, monkeypatch, current_run
):
    """Under api_key billing, the call creates the VM with the key as a Drukbox entry. The
    config that the sandbox runs carries no key. The durable call records none."""
    pasted = await installation_key()
    key = pasted.secrets["value"]
    await SettingsOverride.set_agent_billing(druks_db, name=DUMMY_INSTRUCTION.id, billing="api_key")
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    seen: list[dict] = []
    keys: list[str] = []

    @asynccontextmanager
    async def fake_ephemeral(self, *, idempotency_key, secrets, **_kwargs):
        keys.append(idempotency_key)
        seen.append(secrets)
        yield sandbox

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", fake_ephemeral)

    await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert seen == [
        {
            "anthropic": Secret(
                key,
                host="api.anthropic.com",
                auth_variable="ANTHROPIC_API_KEY",
                auth_header="x-api-key",
                auth_prefix="",
            )
        }
    ]
    config = await get_config(
        db_session(), agent_name=DUMMY_INSTRUCTION.id, account_id=current_run.account_id
    )
    # The VM's key names the pasted key, never its value.
    assert keys == [f"wf-9:{DUMMY_INSTRUCTION.id}:{config.secrets_hash}"]
    assert (config.billing, config.subscription) == ("api_key", None)
    [call] = await AgentCall.list_for_run(db_session(), "wf-9")
    assert (call.subscription_id, call.api_key.audience_name) == (None, "anthropic")
    row = {column.key: getattr(call, column.key) for column in AgentCall.__table__.columns}
    assert key not in json.dumps(row, default=str)


@pytest.mark.parametrize(
    "error_class",
    [
        pytest.param(SandboxValidationError, id="422"),
        pytest.param(SandboxConflictError, id="409"),
    ],
)
async def test_fatal_sdk_error_does_not_trigger_agent_retry(
    druks_db, tmp_path, monkeypatch, current_run, _inline_agent_steps, error_class
):
    """A non-transient SDK failure from acquire is not a HarnessError. It propagates on the
    first attempt with no retry sleep. Only changed inputs fix a validation or a conflict
    failure."""
    _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    fatal = error_class("drukbox refused the entries")
    attempts = 0

    @asynccontextmanager
    async def fatal_ephemeral(self, *, idempotency_key=None, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise fatal
        yield  # pragma: no cover

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", fatal_ephemeral)
    current_run._reap_run = AsyncMock()
    _, sleep = _inline_agent_steps

    with pytest.raises(error_class) as raised:
        await DUMMY_INSTRUCTION()

    assert raised.value is fatal
    assert attempts == 1
    sleep.assert_not_awaited()
    current_run._reap_run.assert_not_awaited()


async def test_recovery_supersedes_the_orphaned_running_call(druks_db):
    """A worker crash leaves a RUNNING row. The recovered step runs again with a fresh id
    and abandons the orphan. The timeline then shows one live step."""
    engine = _step_engine()
    await AgentCall.start(
        engine,
        call_id="a",
        run_id="wf-9",
        model="m",
        harness="claude",
        agent="summarize",
        host_id="h",
        subscription_id=None,
        api_key_id=(await installation_key()).id,
    )
    await AgentCall.start(
        engine,
        call_id="b",
        run_id="wf-9",
        model="m",
        harness="claude",
        agent="summarize",
        host_id="h",
        subscription_id=None,
        api_key_id=(await installation_key()).id,
    )

    by_id = {call.id: call for call in await AgentCall.list_for_run(db_session(), "wf-9")}
    assert by_id["a"].status == "abandoned"
    assert by_id["a"].finished_at
    assert by_id["b"].status == "running"


async def test_an_after_agent_hook_call_leaves_the_hooked_call_running(druks_db):
    for call_id, agent in (("hooked", "implement"), ("hook", "nudge")):
        await AgentCall.start(
            _step_engine(),
            call_id=call_id,
            run_id="wf-9",
            model="m",
            harness="claude",
            agent=agent,
            host_id="h",
            subscription_id=None,
            api_key_id=(await installation_key()).id,
        )

    calls = await AgentCall.list_for_run(db_session(), "wf-9")
    assert {call.id: call.status for call in calls} == {"hooked": "running", "hook": "running"}


async def test_a_replay_resumes_the_ephemeral_box_through_its_identity(
    druks_db, tmp_path, monkeypatch, current_run
):
    """A crashed attempt left a bound box under a live identity. The replay resumes
    that box and creates no identity."""
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    subscription = await db_session().scalar(
        select(VaultSecret).where(VaultSecret.kind == SecretKind.SUBSCRIPTION)
    )
    identity, _ = await SandboxIdentity.create(
        db_session(),
        account_id=current_run.account_id,
        run_id="wf-9",
        scoped_to=DUMMY_INSTRUCTION.id,
        secret_refs=[SecretRef(name="anthropic", secret_id=subscription.id)],
        secrets_hash="",
    )
    await identity.bind("host-crashed")
    resumed: list[str] = []

    @asynccontextmanager
    async def fake_resume(self, *, host_id):
        resumed.append(host_id)
        yield sandbox

    @asynccontextmanager
    async def fake_ephemeral(self, **_kwargs):
        pytest.fail("the replay provisioned a new box")
        yield

    monkeypatch.setattr("druks.sandbox.client.Client.resume", fake_resume)
    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", fake_ephemeral)

    result = await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert result == DummyOutput(ok=True)
    assert resumed == ["host-crashed"]
    assert [row.id for row in await _identities("wf-9")] == [identity.id]


async def test_event_requires_an_artifact(druks_db, tmp_path, monkeypatch, current_run):
    sandbox = _patch_runtime(monkeypatch, tmp_path, {"ok": True})
    _patch_ephemeral(monkeypatch, sandbox)
    monkeypatch.setattr(DummyOutput, "to_event", lambda self: {"topic": "review.completed"})

    with pytest.raises(WorkflowError, match="without an artifact"):
        await DUMMY_INSTRUCTION._run(workflow_id="wf-9")

    assert (await AgentCall.list_for_run(db_session(), "wf-9"))[0].status == "failed"
