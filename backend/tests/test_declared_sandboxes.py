import hashlib
import importlib
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import druks.workflows as workflow_module
import pytest
from druks.apps import App
from druks.browser.sessions import BrowserSession
from druks.exceptions import ObjectNotFound
from druks.sandbox import client as client_module
from druks.sandbox import datastructures, templates
from druks.sandbox.client import Client
from druks.sandbox.constants import WORKFLOW_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import Sandbox
from druks.sandbox.exceptions import TemplateNotFound, TemplateUnavailable
from druks.settings import Machine
from druks.testing import make_settings
from druks.workflows import Workflow
from druks.workspaces import Workspace


def test_sandbox_reads_the_script_beside_its_class_module(monkeypatch, tmp_path):
    package = tmp_path / "sandbox_probe"
    (package / "sandboxes").mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "workflows.py").write_text(
        "from druks.sandbox import Sandbox\n\n\n"
        "class BuildSite:\n"
        "    sandbox = Sandbox(setup='sandboxes/build.sh')\n"
    )
    (package / "sandboxes" / "build.sh").write_bytes(b"#!/bin/sh\ninstall-tool\n")
    monkeypatch.syspath_prepend(tmp_path)

    sandbox = importlib.import_module("sandbox_probe.workflows").BuildSite.sandbox
    script = sandbox.read_setup_script()

    assert script.startswith(b"#!/bin/sh\n")
    assert sandbox.setup_script_hash == hashlib.sha256(script).hexdigest()


def test_a_toolchain_sandbox_runs_the_toolchain_before_its_setup():
    toolchain = Path(datastructures.__file__).with_name("toolchain")

    script = Sandbox(setup="setup.sh", script="install-tool\n", toolchain=True).read_setup_script()

    # The script holds the toolchain and its lock, so the hash changes when either does.
    for name in ("toolchain.sh", "package-lock.json"):
        assert (toolchain / name).read_bytes().rstrip(b"\n") in script
    assert script.endswith(
        b'sh "$druks_toolchain/toolchain.sh" || exit 1\nrm -rf "$druks_toolchain"\ninstall-tool\n'
    )


def test_get_declared_sandboxes_deduplicates_by_content(monkeypatch):
    shared = Sandbox(setup="sandboxes/setup.sh")
    other = Sandbox(setup="sandboxes/other.sh")

    class First:
        kind = "notes.first"
        sandbox = shared

    class Second:
        kind = "notes.second"
        sandbox = other

    app = SimpleNamespace(
        workflows=SimpleNamespace(all=lambda: [First, Second]),
        browser_sessions=SimpleNamespace(all=lambda: []),
    )
    monkeypatch.setattr(templates, "iter_apps", lambda: [app])
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")

    declared = templates.get_declared_sandboxes()

    assert declared == {hashlib.sha256(b"setup").hexdigest(): other}


def test_get_declared_sandboxes_includes_the_browser_when_an_app_declares_a_session(
    monkeypatch, declared_apps
):
    class Notebook(App):
        name = "notebook"
        journal = BrowserSession(site="journal.example")

    monkeypatch.setattr(templates, "iter_apps", lambda: [Notebook])

    declared = templates.get_declared_sandboxes()

    assert declared == {BrowserSession.sandbox.setup_script_hash: BrowserSession.sandbox}


async def test_prepare_sandbox_templates_requests_each_declaration(monkeypatch, capsys):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    object.__setattr__(sandbox, "module", "druks_notes.workflows")
    create_template = AsyncMock(return_value=SimpleNamespace(status="available"))
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates,
        "get_declared_sandboxes",
        lambda extra: {sandbox.setup_script_hash: sandbox},
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(create_template=create_template),
    )

    await templates.prepare_sandbox_templates()

    create_template.assert_awaited_once_with(
        setup_script="setup",
        provider=None,
        base_image="base",
        label="druks_notes.workflows:sandboxes/setup.sh",
    )
    assert capsys.readouterr().out == "druks_notes.workflows:sandboxes/setup.sh: already built\n"
    await templates.prepare_sandbox_templates()
    assert create_template.await_count == 2


async def test_prepare_templates_labels_each_module_and_script(monkeypatch):
    sandboxes = [Sandbox(setup="sandboxes/build.sh"), Sandbox(setup="sandboxes/preview.sh")]
    for sandbox in sandboxes:
        object.__setattr__(sandbox, "module", "site_builder.workflows")
    create_template = AsyncMock(return_value=SimpleNamespace(status="available"))
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: self.setup.encode())
    monkeypatch.setattr(
        datastructures, "get_settings", lambda: SimpleNamespace(sandbox=SimpleNamespace(image=""))
    )
    monkeypatch.setattr(
        templates,
        "get_declared_sandboxes",
        lambda extra: {sandbox.setup_script_hash: sandbox for sandbox in sandboxes},
    )
    monkeypatch.setattr(
        templates, "sandbox_client", SimpleNamespace(create_template=create_template)
    )

    await templates.prepare_sandbox_templates()

    assert [call.kwargs["label"] for call in create_template.await_args_list] == [
        "site_builder.workflows:sandboxes/build.sh",
        "site_builder.workflows:sandboxes/preview.sh",
    ]
    assert not any(call.kwargs["base_image"] for call in create_template.await_args_list)

    create_template.reset_mock()
    await templates.prepare_sandbox_templates(
        labels=["site_builder.workflows:sandboxes/preview.sh"]
    )
    assert [call.kwargs["label"] for call in create_template.await_args_list] == [
        "site_builder.workflows:sandboxes/preview.sh"
    ]
    with pytest.raises(ObjectNotFound, match="label site_builder.workflows:sandboxes/missing.sh"):
        await templates.prepare_sandbox_templates(
            labels=["site_builder.workflows:sandboxes/missing.sh"]
        )


async def test_a_sandbox_on_its_own_provider_builds_on_that_provider_image(monkeypatch):
    sandbox = Sandbox(setup="sandboxes/browser.sh", provider="docker")
    object.__setattr__(sandbox, "module", "druks.browser.sessions")
    create_template = AsyncMock(return_value=SimpleNamespace(status="available"))
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates, "get_declared_sandboxes", lambda extra: {sandbox.setup_script_hash: sandbox}
    )
    monkeypatch.setattr(
        templates, "sandbox_client", SimpleNamespace(create_template=create_template)
    )

    await templates.prepare_sandbox_templates()

    create_template.assert_awaited_once_with(
        setup_script="setup",
        provider="docker",
        base_image=None,
        label="druks.browser.sessions:sandboxes/browser.sh",
    )


async def test_prepare_sandbox_templates_waits_for_each_build_and_reports_a_failure(
    monkeypatch,
):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    object.__setattr__(sandbox, "module", "druks_notes.workflows")
    create_template = AsyncMock(return_value=SimpleNamespace(status="building", base_image="base"))
    get_template = AsyncMock(
        side_effect=[
            SimpleNamespace(status="building"),
            SimpleNamespace(status="failed", last_error="OSError: builder crashed"),
        ]
    )
    sleep = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates, "get_declared_sandboxes", lambda extra: {sandbox.setup_script_hash: sandbox}
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(create_template=create_template, get_template=get_template),
    )
    monkeypatch.setattr(templates.asyncio, "sleep", sleep)

    with pytest.raises(
        TemplateUnavailable, match="sandboxes/setup.sh failed to build: OSError: builder crashed"
    ):
        await templates.prepare_sandbox_templates()

    assert sleep.await_count == 2
    get_template.assert_awaited_with(
        provider=None, base_image="base", setup_script_hash=hashlib.sha256(b"setup").hexdigest()
    )


async def test_get_template_id_uses_available_template(monkeypatch):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    template = SimpleNamespace(id="template-1", status="available")
    get_template = AsyncMock(return_value=template)
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(get_template=get_template),
    )

    assert await templates.get_template_id(sandbox) == "template-1"
    get_template.assert_awaited_once_with(
        provider=None, base_image="base", setup_script_hash=hashlib.sha256(b"setup").hexdigest()
    )


async def test_get_template_id_waits_with_visible_phase(monkeypatch):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    get_template = AsyncMock(
        side_effect=[
            SimpleNamespace(id="template-1", status="building"),
            SimpleNamespace(id="template-1", status="available"),
        ]
    )
    set_run_phase = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(get_template=get_template),
    )
    monkeypatch.setattr(templates, "set_run_phase", set_run_phase)
    monkeypatch.setattr(templates.asyncio, "sleep", sleep)

    assert await templates.get_template_id(sandbox) == "template-1"
    set_run_phase.assert_awaited_once_with("sandbox_building")
    sleep.assert_awaited_once_with(templates._TEMPLATE_POLL_SECONDS)
    assert get_template.await_count == 2


async def test_get_template_id_without_wait_refuses_a_building_template(monkeypatch):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    set_run_phase = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            get_template=AsyncMock(return_value=SimpleNamespace(id="template-1", status="building"))
        ),
    )
    monkeypatch.setattr(templates, "set_run_phase", set_run_phase)

    with pytest.raises(TemplateUnavailable, match="building.*druks sandboxes build"):
        await templates.get_template_id(sandbox, wait=False)
    set_run_phase.assert_not_awaited()


async def test_get_template_id_rejects_missing_template(monkeypatch):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(get_template=AsyncMock(side_effect=TemplateNotFound("missing"))),
    )

    with pytest.raises(TemplateUnavailable, match="missing.*druks sandboxes build"):
        await templates.get_template_id(sandbox)


async def test_get_template_id_rejects_failed_template(monkeypatch):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            get_template=AsyncMock(return_value=SimpleNamespace(id="template-1", status="failed"))
        ),
    )

    with pytest.raises(TemplateUnavailable, match="failed.*druks sandboxes build"):
        await templates.get_template_id(sandbox)


MACHINES = {
    "machines": {
        "standard": {"provider": "exe"},
        "big": {"provider": "exe", "cpu": 8, "memory_gb": 16},
    },
    "machine": "standard",
}


@pytest.mark.parametrize(
    ("provider", "machine"),
    [(None, Machine(provider="exe")), ("docker", Machine(provider="docker"))],
    ids=["default_machine", "sandbox_provider_wins"],
)
async def test_warm_lease_uses_workflow_template(monkeypatch, tmp_path, provider, machine):
    sandbox = Sandbox(setup="sandboxes/setup.sh", provider=provider)
    settings = make_settings(tmp_path, sandbox=MACHINES)
    host = SimpleNamespace(
        id="host-1",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    provision = AsyncMock(return_value=host)
    resolve = AsyncMock(return_value="template-1")
    workflow = Workflow.__new__(Workflow)
    workflow.steps_reuse_sandbox = True
    workflow.sandbox = sandbox
    workflow._workflow_id = "run-1"
    workflow._host = None
    workflow._subject = None
    workflow.account_id = None
    monkeypatch.setattr(
        workflow_module,
        "sandbox_client",
        SimpleNamespace(provision=provision),
    )
    monkeypatch.setattr(workflow_module, "get_template_id", resolve)
    monkeypatch.setattr(workflow_module, "set_run_phase", AsyncMock())
    monkeypatch.setattr(workflow_module, "get_settings", lambda: settings)

    assert (
        await workflow._lease_host(SimpleNamespace(secrets={}, secret_refs=[], secrets_hash=""), [])
        == "host-1"
    )
    resolve.assert_awaited_once_with(sandbox)
    # An agent's box takes no size. It runs on the default machine, or on the provider of
    # its template.
    provision.assert_awaited_once_with(
        machine=machine,
        idempotency_key="run-1:workflow",
        secrets={},
        template="template-1",
        identity=None,
        lease_seconds=WORKFLOW_HOST_LEASE_SECONDS,
        env=None,
    )


async def test_ephemeral_lease_uses_workflow_template_and_env(monkeypatch, tmp_path):
    sandbox = Sandbox(setup="sandboxes/setup.sh", env={"DATABASE_URL": "postgres://localhost"})
    settings = make_settings(tmp_path, sandbox=MACHINES)
    calls = []
    box = SimpleNamespace(id="host-1")

    @asynccontextmanager
    async def ephemeral(**kwargs):
        calls.append(kwargs)
        yield box

    workflow = Workflow.__new__(Workflow)
    workflow.sandbox = sandbox
    workflow._workflow_id = "run-1"
    workflow.account_id = None
    resolve = AsyncMock(return_value="template-1")
    monkeypatch.setattr(
        workflow_module,
        "sandbox_client",
        SimpleNamespace(ephemeral=ephemeral, lease=lambda **kwargs: nullcontext()),
    )
    monkeypatch.setattr(workflow_module, "get_template_id", resolve)
    monkeypatch.setattr(workflow_module, "set_run_phase", AsyncMock())
    monkeypatch.setattr(workflow_module, "get_settings", lambda: settings)

    async with workflow._workspace(
        None, "summarize", [], workspace=Workspace(None), secrets={}, secrets_hash=""
    ) as workspace:
        assert workspace.host is box

    resolve.assert_awaited_once_with(sandbox)
    assert calls == [
        {
            "machine": Machine(provider="exe"),
            "idempotency_key": "run-1:summarize",
            "secrets": {},
            "template": "template-1",
            "identity": None,
            "lease_seconds": WORKFLOW_HOST_LEASE_SECONDS,
            "env": {"DATABASE_URL": "postgres://localhost"},
        }
    ]


async def test_a_workflow_without_a_sandbox_boots_the_toolchain_template(monkeypatch):
    calls = []
    box = SimpleNamespace(id="host-1")

    @asynccontextmanager
    async def ephemeral(**kwargs):
        calls.append(kwargs)
        yield box

    workflow = Workflow.__new__(Workflow)
    workflow._workflow_id = "run-1"
    workflow.account_id = None
    resolve = AsyncMock(return_value="toolchain-template")
    monkeypatch.setattr(
        workflow_module,
        "sandbox_client",
        SimpleNamespace(ephemeral=ephemeral, lease=lambda **kwargs: nullcontext()),
    )
    monkeypatch.setattr(workflow_module, "get_template_id", resolve)
    monkeypatch.setattr(workflow_module, "set_run_phase", AsyncMock())

    async with workflow._workspace(
        None, "summarize", [], workspace=Workspace(None), secrets={}, secrets_hash=""
    ):
        pass

    resolve.assert_awaited_once_with(Sandbox(setup="toolchain", script=ANY, toolchain=True))
    assert calls[0]["template"] == "toolchain-template"


async def test_client_template_primitives_use_sdk_contract(monkeypatch):
    created = SimpleNamespace(id="template-1", status="building")
    other_base = SimpleNamespace(
        id="template-0", status="available", setup_script_hash="hash-1", base_image="older"
    )
    listed = SimpleNamespace(
        id="template-1", status="available", setup_script_hash="hash-1", base_image="base"
    )
    previous = SimpleNamespace(
        id="previous-digest", status="available", setup_script_hash="hash-1", base_image="base"
    )

    class FakeAPI:
        def __init__(self):
            self.create_template = AsyncMock(return_value=created)
            self.list_templates = AsyncMock(return_value=[other_base, listed, previous])
            self.aclose = AsyncMock()

    api = FakeAPI()
    client = Client()
    monkeypatch.setattr(Client, "_api", lambda self: api)

    assert (
        await client.create_template(
            setup_script="setup", provider=None, base_image="base", label="notes"
        )
        is created
    )
    assert (
        await client.get_template(provider=None, base_image="base", setup_script_hash="hash-1")
        is listed
    )
    assert await client.get_template(provider=None, setup_script_hash="hash-1") is other_base
    with pytest.raises(TemplateNotFound):
        await client.get_template(provider=None, setup_script_hash="hash-2")
    api.create_template.assert_awaited_once_with(
        setup_script="setup", provider=None, base_image="base", label="notes"
    )
    assert api.aclose.await_count == 4


async def test_client_templates_run_on_the_default_machine_s_provider(monkeypatch):
    on_docker = SimpleNamespace(
        id="template-docker", provider="docker", setup_script_hash="hash-1", base_image="base"
    )
    on_exe = SimpleNamespace(
        id="template-exe", provider="exe", setup_script_hash="hash-1", base_image="base"
    )
    api = SimpleNamespace(
        create_template=AsyncMock(),
        list_templates=AsyncMock(return_value=[on_docker, on_exe]),
        aclose=AsyncMock(),
    )
    monkeypatch.setattr(Client, "_api", lambda self: api)
    monkeypatch.setattr(
        client_module,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(default_machine=Machine(provider="exe"))),
    )
    client = Client()

    assert await client.get_template(provider=None, setup_script_hash="hash-1") is on_exe
    assert await client.get_template(provider="docker", setup_script_hash="hash-1") is on_docker
    await client.create_template(setup_script="setup", provider=None, base_image=None, label="a")
    await client.create_template(
        setup_script="setup", provider="docker", base_image=None, label="b"
    )

    assert [call.kwargs["provider"] for call in api.create_template.await_args_list] == [
        "exe",
        "docker",
    ]


@pytest.mark.parametrize("status", ["available", "failed"])
async def test_a_sandbox_builds_its_template_and_reports_a_failure(monkeypatch, status):
    sandbox = Sandbox(setup="setup.sh", script="apt-get install -y redis")
    built = SimpleNamespace(status=status, id="template-1", last_error="OSError: no disk")
    create_template = AsyncMock(return_value=SimpleNamespace(status="building"))
    phases = []

    async def set_run_phase(phase):
        phases.append(phase)

    monkeypatch.setattr(
        datastructures,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(image="base")),
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            create_template=create_template, get_template=AsyncMock(return_value=built)
        ),
    )
    monkeypatch.setattr(templates, "set_run_phase", set_run_phase)
    monkeypatch.setattr(templates.asyncio, "sleep", AsyncMock())

    if status == "available":
        assert await sandbox.build(label="acme/widget:setup.sh") == built
    else:
        with pytest.raises(TemplateUnavailable, match="setup.sh failed to build: OSError"):
            await sandbox.build(label="acme/widget:setup.sh")

    assert phases == ["sandbox_building"]
    create_template.assert_awaited_once_with(
        setup_script="apt-get install -y redis",
        provider=None,
        base_image="base",
        label="acme/widget:setup.sh",
    )
