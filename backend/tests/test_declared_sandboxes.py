import asyncio
import hashlib
import importlib
import json
from contextlib import asynccontextmanager, nullcontext
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, call

import druks.workflows as workflow_module
import httpx
import pytest
from drukbox_sdk import SandboxTemplate
from drukbox_sdk.exceptions import (
    SandboxProvisioningError,
    SandboxResponseError,
    SandboxUnavailableError,
)
from druks.exceptions import ObjectNotFound
from druks.harnesses.exceptions import HarnessSandboxProvisioningError, Retry
from druks.sandbox import client as sandbox_client_module
from druks.sandbox import datastructures, templates
from druks.sandbox.client import Client
from druks.sandbox.constants import WORKFLOW_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import Sandbox
from druks.sandbox.exceptions import TemplateNotFound, TemplateUnavailable
from druks.settings import Machine
from druks.testing import make_settings
from druks.workflows import Workflow
from druks.workspaces import Workspace

MACHINES = {
    "machines": {
        "standard": {"provider": "exe"},
        "big": {"provider": "exe", "cpu": 8, "memory_gb": 16},
        "hetzner": {"provider": "hetzner"},
    },
    "machine": "standard",
}


@pytest.fixture
def use_settings(monkeypatch, tmp_path):
    """Give the sandbox module settings with this ``[sandbox]`` table."""

    def use(**sandbox):
        settings = make_settings(tmp_path, sandbox=sandbox)
        monkeypatch.setattr(datastructures, "get_settings", lambda: settings)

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

    script = Sandbox(
        setup="setup.sh", script="install-tool\n", install_toolchain=True
    ).read_setup_script()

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

    # With no provider in druks.toml, Druks names none, and Drukbox builds on its default one.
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


async def test_each_template_builds_on_the_provider_of_its_sandbox_s_machine(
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
    use_settings(image="base", **MACHINES)
    monkeypatch.setattr(
        templates,
        "get_declared_sandboxes",
        lambda extra: {sandbox.setup_script_hash: sandbox for sandbox in (chat, browser)},
    )
    monkeypatch.setattr(
        templates, "sandbox_client", SimpleNamespace(create_template=create_template)
    )

    await templates.prepare_sandbox_templates()

    # The installation image belongs to the default machine's provider. A sandbox that names
    # its provider builds there, on that provider's default image.
    assert [
        (call.kwargs["label"], call.kwargs["provider"], call.kwargs["base_image"])
        for call in create_template.await_args_list
    ] == [
        ("druks.chat.bridge:sandboxes/chat.sh", "exe", "base"),
        ("druks.browser.sessions:sandboxes/browser.sh", "docker", None),
    ]
    assert capsys.readouterr().out.splitlines() == [
        "druks.chat.bridge:sandboxes/chat.sh on exe: already built",
        "druks.browser.sessions:sandboxes/browser.sh on docker: already built",
    ]


async def test_prepare_sandbox_templates_waits_for_each_build_and_reports_a_failure(
    monkeypatch, use_settings
):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    object.__setattr__(sandbox, "module", "druks_notes.workflows")
    create_template = AsyncMock(
        return_value=SimpleNamespace(
            id="template-1", status="building", provider="exe", base_image="base", build_step=""
        )
    )
    reload_template = AsyncMock(
        side_effect=[
            SimpleNamespace(id="template-1", status="building", build_step=""),
            SimpleNamespace(status="failed", last_error="OSError: builder crashed", build_step=""),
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


async def test_prepare_sandbox_templates_prints_each_new_step_and_the_failed_one(
    monkeypatch, use_settings, capsys
):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    object.__setattr__(sandbox, "module", "druks_notes.workflows")
    create_template = AsyncMock(
        return_value=SimpleNamespace(
            id="template-1",
            status="building",
            provider="exe",
            base_image="base",
            build_step="running setup script",
        )
    )
    reload_template = AsyncMock(
        side_effect=[
            SimpleNamespace(id="template-1", status="building", build_step="running setup script"),
            SimpleNamespace(
                id="template-1", status="building", build_step="running setup script: npm ERR!"
            ),
            SimpleNamespace(
                status="failed",
                last_error="DockerProviderError: exit 1",
                build_step="running setup script: npm ERR!",
            ),
        ]
    )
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
    monkeypatch.setattr(templates.asyncio, "sleep", AsyncMock())

    with pytest.raises(TemplateUnavailable) as error:
        await templates.prepare_sandbox_templates()

    # A failed build names the step it failed in.
    assert str(error.value) == (
        "sandbox template druks_notes.workflows:sandboxes/setup.sh on exe failed to build "
        'in "running setup script: npm ERR!": DockerProviderError: exit 1'
    )
    # A step prints once, when it changes.
    assert capsys.readouterr().out == (
        "druks_notes.workflows:sandboxes/setup.sh on exe: building on base\n"
        "druks_notes.workflows:sandboxes/setup.sh on exe: running setup script (0s)\n"
        "druks_notes.workflows:sandboxes/setup.sh on exe: running setup script: npm ERR! (0s)\n"
    )


async def test_prepare_sandbox_templates_starts_every_build_before_one_ends(
    monkeypatch, use_settings
):
    sandboxes = [Sandbox(setup="sandboxes/build.sh"), Sandbox(setup="sandboxes/preview.sh")]
    started = []

    async def create_template(**kwargs):
        started.append(kwargs["label"])
        return SimpleNamespace(
            id=kwargs["label"], status="building", provider="exe", base_image="base", build_step=""
        )

    async def reload_template(template_id):
        assert len(started) == len(sandboxes)
        return SimpleNamespace(id=template_id, status="available")

    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: self.setup.encode())
    use_settings(image="base")
    monkeypatch.setattr(
        templates,
        "get_declared_sandboxes",
        lambda extra: {sandbox.setup_script_hash: sandbox for sandbox in sandboxes},
    )
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(create_template=create_template, reload_template=reload_template),
    )
    monkeypatch.setattr(templates, "_TEMPLATE_POLL_SECONDS", 0)

    await templates.prepare_sandbox_templates()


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

    assert await templates.get_template_id(sandbox) == "template-1"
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

    assert await templates.get_template_id(sandbox) == "template-1"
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
        await templates.get_template_id(sandbox, wait=False)
    set_run_phase.assert_not_awaited()


@pytest.mark.parametrize("wait", [True, False], ids=["wait", "no_wait"])
async def test_get_template_id_rejects_missing_template(monkeypatch, use_settings, wait):
    sandbox = Sandbox(setup="sandboxes/setup.sh")
    create_template = AsyncMock()
    monkeypatch.setattr(Sandbox, "read_setup_script", lambda self: b"setup")
    use_settings(image="base")
    monkeypatch.setattr(
        templates,
        "sandbox_client",
        SimpleNamespace(
            create_template=create_template,
            get_template=AsyncMock(side_effect=TemplateNotFound("missing")),
        ),
    )

    with pytest.raises(TemplateUnavailable, match="missing.*druks sandboxes build"):
        await templates.get_template_id(sandbox, wait=wait)
    # A box starts no build. `druks sandboxes build` does.
    create_template.assert_not_awaited()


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
        await templates.get_template_id(sandbox)


def test_the_installation_image_is_the_base_on_the_default_machine_s_provider(use_settings):
    use_settings(image="base", **MACHINES)

    assert Sandbox(setup="sandboxes/setup.sh").get_base_image() == "base"
    assert Sandbox(setup="sandboxes/setup.sh", machine="hetzner").get_base_image() == ""
    assert Sandbox(setup="sandboxes/setup.sh", provider="exe").get_base_image() == ""


@pytest.mark.parametrize(
    ("provider", "machine"),
    [(None, Machine(provider="exe", name="standard")), ("docker", Machine(provider="docker"))],
    ids=["default_machine", "sandbox_provider_wins"],
)
async def test_warm_lease_uses_workflow_template(
    druks_db, monkeypatch, use_settings, provider, machine
):
    sandbox = Sandbox(setup="sandboxes/setup.sh", provider=provider)
    use_settings(**MACHINES)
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

    assert (
        await workflow._lease_host(
            SimpleNamespace(secrets={}, secret_refs=[], secrets_hash=""), [], {}
        )
        == "host-1"
    )
    resolve.assert_awaited_once_with(sandbox)
    provision.assert_awaited_once_with(
        machine=machine,
        idempotency_key="run-1:workflow",
        secrets={},
        template="template-1",
        identity=None,
        lease_seconds=WORKFLOW_HOST_LEASE_SECONDS,
        env=None,
    )


async def test_ephemeral_lease_uses_workflow_template_and_env(druks_db, monkeypatch, use_settings):
    sandbox = Sandbox(setup="sandboxes/setup.sh", env={"DATABASE_URL": "postgres://localhost"})
    use_settings(**MACHINES)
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

    resolve.assert_awaited_once_with(sandbox)
    assert calls == [
        {
            "machine": Machine(provider="exe", name="standard"),
            "idempotency_key": "run-1:summarize",
            "secrets": {},
            "template": "template-1",
            "identity": None,
            "lease_seconds": WORKFLOW_HOST_LEASE_SECONDS,
            "env": {"DATABASE_URL": "postgres://localhost", "ACME_ACCOUNT_ID": "acct-7"},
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
        None, "summarize", [], workspace=Workspace(None), secrets={}, secrets_hash="", env={}
    ):
        pass

    resolve.assert_awaited_once_with(Sandbox(setup="toolchain", script=ANY, install_toolchain=True))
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
        await client.get_template(provider="", base_image="base", setup_script_hash="hash-1")
        is listed
    )
    assert await client.get_template(provider="", setup_script_hash="hash-1") is other_base
    with pytest.raises(TemplateNotFound):
        await client.get_template(provider="", setup_script_hash="hash-2")
    assert api.list_templates.await_count == 3
    assert await client.reload_template("template-1") is listed
    api.create_template.assert_awaited_once_with(
        setup_script="setup", provider=None, base_image="base", label="notes"
    )
    api.get_template.assert_awaited_once_with("template-1")
    assert api.aclose.await_count == 5


async def test_client_finds_no_template_of_a_script_on_two_providers_when_druks_names_none(
    monkeypatch,
):
    # With no provider in druks.toml, only Drukbox knows its default one. The newest template
    # of the script can be the one of another provider, which does not boot on the default one.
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
    client = Client()

    with pytest.raises(TemplateNotFound):
        await client.get_template(provider="", setup_script_hash="hash-1")
    assert await client.get_template(provider="exe", setup_script_hash="hash-1") is on_exe
    assert await client.get_template(provider="docker", setup_script_hash="hash-1") is on_docker


@pytest.mark.parametrize(
    "sdk_error",
    [SandboxProvisioningError("bad gateway"), SandboxUnavailableError("transport failed")],
    ids=["provisioning", "unavailable"],
)
@pytest.mark.parametrize("failing_call", ["create_template", "get_template", "list_templates"])
async def test_a_transient_drukbox_error_in_a_template_call_is_retried(
    monkeypatch, use_settings, failing_call, sdk_error
):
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
    sandbox = Sandbox(setup="setup.sh", script="true")

    with pytest.raises(HarnessSandboxProvisioningError) as raised:
        if failing_call == "list_templates":
            # A box looks its template up in the list.
            await templates.get_template_id(sandbox)
        else:
            # A build starts the template and follows it by its id.
            await sandbox.build(label="acme/widget:setup.sh")

    assert raised.value.retry is Retry.TRANSIENT
    assert raised.value.__cause__ is sdk_error


async def test_a_template_request_waits_longer_than_the_other_drukbox_calls(monkeypatch, tmp_path):
    # Drukbox downloads the base image before it answers.
    template = {field.name: "" for field in fields(SandboxTemplate)} | {"status": "building"}

    async def answer_late(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(0.5)
        body = json.dumps(template).encode()
        writer.write(b"HTTP/1.1 202 Accepted\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
        writer.close()

    server = await asyncio.start_server(answer_late, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    settings = make_settings(
        tmp_path, sandbox={"service_url": url, "service_token": "token", "timeout": 0.1}
    )
    monkeypatch.setattr(sandbox_client_module, "get_settings", lambda: settings)

    async with server:
        created = await Client().create_template(
            setup_script="true", provider="exe", base_image=None, label="notes"
        )
        assert created.status == "building"
        with pytest.raises(HarnessSandboxProvisioningError) as raised:
            await Client().reload_template("template-1")
        assert isinstance(raised.value.__cause__.__cause__, httpx.ReadTimeout)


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
    sandbox = Sandbox(setup="setup.sh", script="apt-get install -y redis", machine="hetzner")
    built = SimpleNamespace(
        status=status,
        id="template-1",
        last_error="OSError: no disk",
        build_step="running setup script: no space left on device",
    )
    create_template = AsyncMock(return_value=SimpleNamespace(id="template-1", status="building"))
    phases = []

    async def set_run_phase(phase):
        phases.append(phase)

    use_settings(image="base", **MACHINES)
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
        assert await sandbox.build(label="acme/widget:setup.sh") == built
    else:
        # A failed run names the step too.
        with pytest.raises(TemplateUnavailable) as error:
            await sandbox.build(label="acme/widget:setup.sh")
        assert str(error.value) == (
            "sandbox template acme/widget:setup.sh failed to build in "
            '"running setup script: no space left on device": OSError: no disk'
        )

    assert phases == ["sandbox_building"]
    # The template builds on the provider of the sandbox's machine.
    create_template.assert_awaited_once_with(
        setup_script="apt-get install -y redis",
        provider="hetzner",
        base_image=None,
        label="acme/widget:setup.sh",
    )
