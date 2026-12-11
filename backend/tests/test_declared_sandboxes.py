import hashlib
import importlib
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, call

import druks.workflows as workflow_module
import pytest
from drukbox_sdk.exceptions import (
    SandboxProvisioningError,
    SandboxResponseError,
    SandboxUnavailableError,
)
from druks.db import db_session
from druks.exceptions import ObjectNotFound
from druks.harnesses.exceptions import HarnessSandboxProvisioningError, Retry
from druks.sandbox import client as client_module
from druks.sandbox import datastructures, templates
from druks.sandbox.client import Client
from druks.sandbox.constants import WORKFLOW_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import Sandbox
from druks.sandbox.exceptions import TemplateNotFound, TemplateUnavailable
from druks.sandbox.models import SecretRef
from druks.settings import Machine
from druks.testing import make_settings
from druks.user_settings.models import InstallationSettings
from druks.workflows import Workflow
from druks.workspaces import Workspace


@pytest.fixture
def use_settings(monkeypatch, tmp_path):
    """Give the sandbox and template modules settings with this ``[sandbox]`` table."""

    def use(**sandbox):
        settings = make_settings(tmp_path, sandbox=sandbox)
        for module in (datastructures, templates):
            monkeypatch.setattr(module, "get_settings", lambda: settings)

    return use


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

    app = SimpleNamespace(workflows=SimpleNamespace(all=lambda: [First, Second]))
    monkeypatch.setattr(templates, "iter_apps", lambda: [app])
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")

    declared = templates.get_declared_sandboxes()

    assert declared == {hashlib.sha256(b"setup").hexdigest(): other}


async def test_prepare_sandbox_templates_requests_each_declaration(
    monkeypatch, use_settings, capsys
):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    object.__setattr__(sandbox, "module", "druks_notes.workflows")
    create_template = AsyncMock(return_value=SimpleNamespace(status="available", provider="exe"))
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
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

    # With no machines, Druks names no provider, and Drukbox builds on its default one.
    create_template.assert_awaited_once_with(
        setup_script="setup",
        provider="",
        base_image="base",
        label="druks_notes.workflows:sandboxes/setup.sh",
    )
    assert (
        capsys.readouterr().out
        == "druks_notes.workflows:sandboxes/setup.sh on exe: already built\n"
    )
    await templates.prepare_sandbox_templates()
    assert create_template.await_count == 2


async def test_prepare_templates_labels_each_module_and_script(monkeypatch, use_settings):
    sandboxes = [Sandbox(setup="sandboxes/build.sh"), Sandbox(setup="sandboxes/preview.sh")]
    for sandbox in sandboxes:
        object.__setattr__(sandbox, "module", "site_builder.workflows")
    create_template = AsyncMock(return_value=SimpleNamespace(status="available", provider="exe"))
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: self.setup.encode())
    use_settings(image="")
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


async def test_templates_build_on_the_default_machine_or_the_named_providers(
    monkeypatch, use_settings, capsys
):
    chat = Sandbox(setup="sandboxes/chat.sh")
    object.__setattr__(chat, "module", "druks.chat.bridge")
    browser = Sandbox(setup="sandboxes/browser.sh", provider="docker")
    object.__setattr__(browser, "module", "druks.browser.sessions")

    async def create_template(**kwargs):
        return SimpleNamespace(status="available", provider=kwargs["provider"])

    create_template = AsyncMock(side_effect=create_template)
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: self.setup.encode())
    use_settings(
        image="base",
        machines={
            "standard": {"provider": "exe"},
            "big": {"provider": "exe", "cpu": 8, "memory_gb": 16},
            "local": {"provider": "docker"},
            "hetzner-big": {"provider": "hetzner", "instance_type": "cx53"},
        },
        machine="standard",
    )
    monkeypatch.setattr(
        templates,
        "get_declared_sandboxes",
        lambda extra: {sandbox.setup_script_hash: sandbox for sandbox in (chat, browser)},
    )
    monkeypatch.setattr(
        templates, "sandbox_client", SimpleNamespace(create_template=create_template)
    )

    def builds():
        return [
            (call.kwargs["label"], call.kwargs["provider"], call.kwargs["base_image"])
            for call in create_template.await_args_list
        ]

    await templates.prepare_sandbox_templates()

    # A box on another machine's provider builds its template on first use. The
    # installation image belongs to the default machine's provider. A sandbox that names
    # its provider builds only there.
    assert builds() == [
        ("druks.chat.bridge:sandboxes/chat.sh", "exe", "base"),
        ("druks.browser.sessions:sandboxes/browser.sh", "docker", None),
    ]
    assert capsys.readouterr().out.splitlines()[0] == (
        "druks.chat.bridge:sandboxes/chat.sh on exe: already built"
    )

    create_template.reset_mock()
    await templates.prepare_sandbox_templates(providers=["hetzner", "exe", "hetzner"])

    assert builds() == [
        ("druks.chat.bridge:sandboxes/chat.sh", "hetzner", None),
        ("druks.chat.bridge:sandboxes/chat.sh", "exe", "base"),
    ]
    assert capsys.readouterr().out.splitlines()[-1] == (
        "druks.browser.sessions:sandboxes/browser.sh: runs only on docker, skipped"
    )
    with pytest.raises(TemplateUnavailable, match="runs only on docker"):
        await templates.prepare_sandbox_templates(
            labels=["druks.browser.sessions:sandboxes/browser.sh"], providers=["hetzner"]
        )

    create_template.reset_mock()
    await templates.prepare_sandbox_templates(providers=["docker"])

    assert builds() == [
        ("druks.chat.bridge:sandboxes/chat.sh", "docker", None),
        ("druks.browser.sessions:sandboxes/browser.sh", "docker", None),
    ]


async def test_prepare_sandbox_templates_waits_for_each_build_and_reports_a_failure(
    monkeypatch, use_settings
):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    object.__setattr__(sandbox, "module", "druks_notes.workflows")
    create_template = AsyncMock(
        return_value=SimpleNamespace(
            id="template-1", status="building", provider="exe", base_image="base"
        )
    )
    reload_template = AsyncMock(
        side_effect=[
            SimpleNamespace(id="template-1", status="building"),
            SimpleNamespace(status="failed", last_error="OSError: builder crashed"),
        ]
    )
    sleep = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
    monkeypatch.setattr(
        templates, "get_declared_sandboxes", lambda extra: {sandbox.setup_script_hash: sandbox}
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(create_template=create_template, reload_template=reload_template),
    )
    monkeypatch.setattr(templates.asyncio, "sleep", sleep)

    with pytest.raises(
        TemplateUnavailable,
        match="sandboxes/setup.sh on exe failed to build: OSError: builder crashed",
    ):
        await templates.prepare_sandbox_templates()

    assert sleep.await_count == 2
    # The id follows the build, so that a template of another provider cannot answer.
    assert reload_template.await_args_list == [call("template-1"), call("template-1")]


async def test_get_template_id_uses_available_template(monkeypatch, use_settings):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    template = SimpleNamespace(id="template-1", status="available")
    get_template = AsyncMock(return_value=template)
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(get_template=get_template),
    )

    assert await templates.get_template_id(sandbox, provider="") == "template-1"
    get_template.assert_awaited_once_with(
        provider="", base_image="base", setup_script_hash=hashlib.sha256(b"setup").hexdigest()
    )


async def test_get_template_id_waits_with_visible_phase(monkeypatch, use_settings):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    get_template = AsyncMock(return_value=SimpleNamespace(id="template-1", status="building"))
    reload_template = AsyncMock(return_value=SimpleNamespace(id="template-1", status="available"))
    set_run_phase = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(get_template=get_template, reload_template=reload_template),
    )
    monkeypatch.setattr(templates, "set_run_phase", set_run_phase)
    monkeypatch.setattr(templates.asyncio, "sleep", sleep)

    assert await templates.get_template_id(sandbox, provider="") == "template-1"
    set_run_phase.assert_awaited_once_with("sandbox_building")
    sleep.assert_awaited_once_with(templates._TEMPLATE_POLL_SECONDS)
    get_template.assert_awaited_once()
    reload_template.assert_awaited_once_with("template-1")


async def test_get_template_id_without_wait_refuses_a_building_template(monkeypatch, use_settings):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    set_run_phase = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            get_template=AsyncMock(return_value=SimpleNamespace(id="template-1", status="building"))
        ),
    )
    monkeypatch.setattr(templates, "set_run_phase", set_run_phase)

    with pytest.raises(TemplateUnavailable, match="building.*druks sandboxes build"):
        await templates.get_template_id(sandbox, provider="", wait=False)
    set_run_phase.assert_not_awaited()


async def test_a_box_on_a_provider_without_the_template_builds_it_on_first_use(
    monkeypatch, use_settings
):
    sandbox = Sandbox(setup="sandboxes/chat.sh")
    object.__setattr__(sandbox, "module", "druks.chat.bridge")
    create_template = AsyncMock(return_value=SimpleNamespace(id="template-2", status="building"))
    get_template = AsyncMock(side_effect=TemplateNotFound("missing"))
    reload_template = AsyncMock(return_value=SimpleNamespace(id="template-2", status="available"))
    set_run_phase = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(
        image="base",
        machines={"standard": {"provider": "exe"}, "hetzner": {"provider": "hetzner"}},
        machine="standard",
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            create_template=create_template,
            get_template=get_template,
            reload_template=reload_template,
        ),
    )
    monkeypatch.setattr(templates, "set_run_phase", set_run_phase)
    monkeypatch.setattr(templates.asyncio, "sleep", AsyncMock())

    assert await templates.get_template_id(sandbox, provider="hetzner") == "template-2"
    set_run_phase.assert_awaited_once_with("sandbox_building")
    create_template.assert_awaited_once_with(
        setup_script="setup",
        provider="hetzner",
        base_image=None,
        label="druks.chat.bridge:sandboxes/chat.sh",
    )
    get_template.assert_awaited_once_with(
        provider="hetzner", base_image="", setup_script_hash=hashlib.sha256(b"setup").hexdigest()
    )
    reload_template.assert_awaited_once_with("template-2")


async def test_get_template_id_without_wait_refuses_a_missing_template(monkeypatch, use_settings):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(get_template=AsyncMock(side_effect=TemplateNotFound("missing"))),
    )

    with pytest.raises(TemplateUnavailable, match="missing.*druks sandboxes build"):
        await templates.get_template_id(sandbox, provider="", wait=False)


async def test_get_template_id_rejects_failed_template(monkeypatch, use_settings):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            get_template=AsyncMock(return_value=SimpleNamespace(id="template-1", status="failed"))
        ),
    )

    with pytest.raises(TemplateUnavailable, match="failed.*druks sandboxes build"):
        await templates.get_template_id(sandbox, provider="")


MACHINES = {
    "machines": {
        "standard": {"provider": "exe"},
        "big": {"provider": "exe", "cpu": 8, "memory_gb": 16},
        "hetzner": {"provider": "hetzner"},
    },
    "machine": "standard",
}


def test_the_installation_image_is_the_base_on_the_default_machine_s_provider(use_settings):
    use_settings(image="base", **MACHINES)
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    names_hetzner = Sandbox(setup="sandboxes/setup.sh", provider="hetzner")

    assert sandbox.get_base_image("exe") == "base"
    assert sandbox.get_base_image("hetzner") == ""
    assert names_hetzner.get_base_image("hetzner") == ""
    # A pin moved the box to the default machine, off the provider that its sandbox names.
    assert names_hetzner.get_base_image("exe") == "base"


@pytest.mark.parametrize(
    ("provider", "choice", "pins", "machine"),
    [
        (None, "", {}, Machine(provider="exe")),
        (None, "hetzner", {}, Machine(provider="hetzner")),
        (None, "removed", {}, Machine(provider="exe")),
        (None, "big", {"agent": "hetzner"}, Machine(provider="hetzner")),
        ("docker", "big", {}, Machine(provider="docker")),
        ("docker", "big", {"agent": "hetzner"}, Machine(provider="hetzner")),
    ],
    ids=[
        "default_machine",
        "choice",
        "removed_choice",
        "pin_wins",
        "sandbox_provider_wins",
        "pin_wins_over_the_sandbox_provider",
    ],
)
async def test_warm_lease_uses_workflow_template(
    druks_db, monkeypatch, tmp_path, provider, choice, pins, machine
):
    installation = await InstallationSettings.get_or_create(druks_db)
    await installation.update(agent_machine=choice)
    await druks_db.commit()
    sandbox = Sandbox(setup="sandboxes/setup.sh", provider=provider)
    settings = make_settings(tmp_path, sandbox={**MACHINES, "pins": pins})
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
        await workflow._lease_host(
            SimpleNamespace(secrets={}, secret_refs=[], secrets_hash=""), [], {}
        )
        == "host-1"
    )
    # The box gets the template of its machine's provider. An agent's box takes no size.
    resolve.assert_awaited_once_with(sandbox, provider=machine.provider)
    provision.assert_awaited_once_with(
        machine=machine,
        idempotency_key="run-1:workflow",
        secrets={},
        template="template-1",
        identity=None,
        lease_seconds=WORKFLOW_HOST_LEASE_SECONDS,
        env=None,
    )


async def test_ephemeral_lease_uses_workflow_template_and_env(druks_db, monkeypatch, tmp_path):
    installation = await InstallationSettings.get_or_create(druks_db)
    await installation.update(agent_machine="hetzner")
    await druks_db.commit()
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
        None,
        "summarize",
        [],
        workspace=Workspace(None),
        secrets={},
        secrets_hash="",
        env={"ACME_ACCOUNT_ID": "acct-7"},
    ) as workspace:
        assert workspace.host is box

    resolve.assert_awaited_once_with(sandbox, provider="hetzner")
    assert calls == [
        {
            "machine": Machine(provider="hetzner"),
            "idempotency_key": "run-1:summarize",
            "secrets": {},
            "template": "template-1",
            "identity": None,
            "lease_seconds": WORKFLOW_HOST_LEASE_SECONDS,
            "env": {"DATABASE_URL": "postgres://localhost", "ACME_ACCOUNT_ID": "acct-7"},
        }
    ]


@pytest.mark.parametrize("is_warm", [True, False], ids=["warm", "ephemeral"])
async def test_a_box_holds_no_transaction_while_its_template_builds(monkeypatch, is_warm):
    in_transaction = []

    async def lookup(session, **kwargs):
        await session.begin()

    async def get_template_id(sandbox, *, provider):
        in_transaction.append(db_session().in_transaction())
        raise TemplateUnavailable("stop before the box")

    workflow = Workflow.__new__(Workflow)
    workflow.steps_reuse_sandbox = is_warm
    workflow._workflow_id = "run-1"
    workflow._host = None
    workflow.account_id = None
    monkeypatch.setattr(workflow_module.SandboxIdentity, "lookup", lookup)
    monkeypatch.setattr(workflow_module, "get_template_id", get_template_id)
    refs = [SecretRef(name="github", secret_id="secret-1", host="github.com")]

    with pytest.raises(TemplateUnavailable, match="stop before the box"):
        if is_warm:
            await workflow._lease_host(SimpleNamespace(secrets={}, secrets_hash=""), refs, {})
        else:
            async with workflow._workspace(
                None,
                "summarize",
                refs,
                workspace=Workspace(None),
                secrets={},
                secrets_hash="",
                env={},
            ):
                pass

    assert in_transaction == [False]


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
        None, "summarize", [], workspace=Workspace(None), secrets={}, secrets_hash="", env={}
    ):
        pass

    resolve.assert_awaited_once_with(
        Sandbox(setup="toolchain", script=ANY, toolchain=True), provider=""
    )
    assert calls[0]["template"] == "toolchain-template"


async def test_client_template_primitives_use_sdk_contract(monkeypatch):
    created = SimpleNamespace(id="template-1", status="building")
    other_base = SimpleNamespace(
        id="template-0",
        status="available",
        provider="exe",
        setup_script_hash="hash-1",
        base_image="older",
    )
    listed = SimpleNamespace(
        id="template-1",
        status="available",
        provider="exe",
        setup_script_hash="hash-1",
        base_image="base",
    )
    previous = SimpleNamespace(
        id="previous-digest",
        status="available",
        provider="exe",
        setup_script_hash="hash-1",
        base_image="base",
    )

    class FakeAPI:
        def __init__(self):
            self.create_template = AsyncMock(return_value=created)
            self.list_templates = AsyncMock(return_value=[other_base, listed, previous])
            self.get_template = AsyncMock(return_value=listed)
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
    # A caller that holds the list reads no second one.
    assert (
        await client.get_template(
            provider=None, base_image="base", setup_script_hash="hash-1", templates=[previous]
        )
        is previous
    )
    assert api.list_templates.await_count == 3
    assert await client.reload_template("template-1") is listed
    api.create_template.assert_awaited_once_with(
        setup_script="setup", provider=None, base_image="base", label="notes"
    )
    api.get_template.assert_awaited_once_with("template-1")
    assert api.aclose.await_count == 5


async def test_client_looks_up_templates_on_the_default_machine_s_provider(monkeypatch):
    on_docker = SimpleNamespace(
        id="template-docker", provider="docker", setup_script_hash="hash-1", base_image="base"
    )
    on_exe = SimpleNamespace(
        id="template-exe", provider="exe", setup_script_hash="hash-1", base_image="base"
    )
    api = SimpleNamespace(
        list_templates=AsyncMock(return_value=[on_docker, on_exe]), aclose=AsyncMock()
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


async def test_client_finds_no_template_of_a_script_on_two_providers_when_druks_names_none(
    monkeypatch,
):
    # With no machines, only Drukbox knows its default provider. The newest template of the
    # script can be the one of another provider, which does not boot on the default one.
    on_docker = SimpleNamespace(
        id="template-docker", provider="docker", setup_script_hash="hash-1", base_image="base"
    )
    on_exe = SimpleNamespace(
        id="template-exe", provider="exe", setup_script_hash="hash-1", base_image="base"
    )
    api = SimpleNamespace(
        list_templates=AsyncMock(return_value=[on_docker, on_exe]), aclose=AsyncMock()
    )
    monkeypatch.setattr(Client, "_api", lambda self: api)
    monkeypatch.setattr(
        client_module,
        "get_settings",
        lambda: SimpleNamespace(sandbox=SimpleNamespace(default_machine=Machine(provider=""))),
    )
    client = Client()

    with pytest.raises(TemplateNotFound):
        await client.get_template(provider=None, setup_script_hash="hash-1")
    assert await client.get_template(provider="exe", setup_script_hash="hash-1") is on_exe


@pytest.mark.parametrize(
    "sdk_error",
    [SandboxProvisioningError("bad gateway"), SandboxUnavailableError("transport failed")],
    ids=["provisioning", "unavailable"],
)
@pytest.mark.parametrize("failing_call", ["create_template", "get_template", "list_templates"])
async def test_a_transient_drukbox_error_in_a_template_build_is_retried(
    monkeypatch, use_settings, failing_call, sdk_error
):
    # A box that has no template looks it up in the list, starts its build, and follows the
    # build by its id.
    api = SimpleNamespace(
        create_template=AsyncMock(return_value=SimpleNamespace(id="template-1", status="building")),
        get_template=AsyncMock(),
        list_templates=AsyncMock(return_value=[]),
        aclose=AsyncMock(),
    )
    getattr(api, failing_call).side_effect = sdk_error
    use_settings()
    monkeypatch.setattr(Client, "_api", lambda self: api)
    monkeypatch.setattr(templates, "set_run_phase", AsyncMock())
    monkeypatch.setattr(templates.asyncio, "sleep", AsyncMock())

    with pytest.raises(HarnessSandboxProvisioningError) as raised:
        await templates.get_template_id(Sandbox(setup="setup.sh", script="true"), provider="exe")

    assert raised.value.retry is Retry.TRANSIENT
    assert raised.value.__cause__ is sdk_error


async def test_a_template_that_drukbox_refuses_to_build_is_unavailable(monkeypatch):
    # Drukbox refuses a provider that builds no templates, and its answer names the provider.
    refusal = SandboxResponseError("VM provider 'aws' does not support TemplateCapability")
    api = SimpleNamespace(create_template=AsyncMock(side_effect=refusal), aclose=AsyncMock())
    monkeypatch.setattr(Client, "_api", lambda self: api)

    with pytest.raises(TemplateUnavailable, match="template notes: VM provider 'aws' does not"):
        await Client().create_template(
            setup_script="true", provider="aws", base_image=None, label="notes"
        )


@pytest.mark.parametrize("status", ["available", "failed"])
async def test_a_sandbox_builds_its_template_and_reports_a_failure(
    monkeypatch, use_settings, status
):
    sandbox = Sandbox(setup="setup.sh", script="apt-get install -y redis")
    built = SimpleNamespace(status=status, id="template-1", last_error="OSError: no disk")
    create_template = AsyncMock(return_value=SimpleNamespace(id="template-1", status="building"))
    phases = []

    async def set_run_phase(phase):
        phases.append(phase)

    use_settings(image="base", pins={"software_factory.rig": "hetzner"}, **MACHINES)
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            create_template=create_template, reload_template=AsyncMock(return_value=built)
        ),
    )
    monkeypatch.setattr(templates, "set_run_phase", set_run_phase)
    monkeypatch.setattr(templates.asyncio, "sleep", AsyncMock())

    if status == "available":
        assert (
            await sandbox.build(label="acme/widget:setup.sh", box="software_factory.rig") == built
        )
    else:
        with pytest.raises(TemplateUnavailable, match="setup.sh failed to build: OSError"):
            await sandbox.build(label="acme/widget:setup.sh", box="software_factory.rig")

    # The template builds on the provider of the box's machine.
    assert phases == ["sandbox_building"]
    create_template.assert_awaited_once_with(
        setup_script="apt-get install -y redis",
        provider="hetzner",
        base_image=None,
        label="acme/widget:setup.sh",
    )
