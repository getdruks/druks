import asyncio
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import connect_provider
from dbos import DBOS
from drukbox_sdk import SandboxHost as SandboxHostRecord
from drukbox_sdk import Secret
from drukbox_sdk.exceptions import (
    SandboxAuthError,
    SandboxCapacityError,
    SandboxConflictError,
    SandboxNotFoundError,
    SandboxProviderUnavailableError,
    SandboxProvisioningError,
    SandboxUnavailableError,
    SandboxValidationError,
)
from druks.accounts.models import Account
from druks.db import db_session
from druks.durable.models import Run
from druks.harnesses.exceptions import HarnessSandboxProvisioningError, Retry
from druks.harnesses.providers import AnthropicProvider
from druks.models import Base
from druks.sandbox import credentials, layout, repo
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.sandbox.datastructures import Credentials, HomeCopy, HomeFile
from druks.sandbox.exceptions import ExecFailed, HostGone, SandboxUnreachable
from druks.sandbox.models import SandboxBox, SandboxIdentity, SecretRef
from druks.settings import Machine, Sandbox
from druks.testing import seed_run
from druks_field_notes.workflows import Summarize
from sqlalchemy import delete, select

NO_MACHINE = Machine(provider="")


@dataclass
class _FakeUpload:
    local: Path
    remote: str


class _FakeSandbox:
    def __init__(self, host_id: str = "host-xyz") -> None:
        self.id = host_id  # mirrors real Host.id (== record.id)
        self.ssh_username = "root"  # mirrors real Host.ssh_username
        self.exec_log: list[tuple[list[str], float]] = []
        self.uploads: list[_FakeUpload] = []
        self.secrets: list[tuple[str, str]] = []  # (secret, remote)
        self.aclose_calls = 0
        # Per-test injection points.
        self.exec_results: dict[int, subprocess.CompletedProcess[str]] = {}
        self.default_exec_result = subprocess.CompletedProcess([], 0, "", "")

    async def exec(
        self, command: list[str], *, timeout: float = 30.0
    ) -> subprocess.CompletedProcess[str]:
        index = len(self.exec_log)
        self.exec_log.append((command, timeout))
        return self.exec_results.get(index, self.default_exec_result)

    async def upload_file(
        self,
        *,
        local: Path,
        remote: str,
        mode: int = 0o600,
    ) -> None:
        del mode  # tested at the Host level, not via the fake
        self.uploads.append(_FakeUpload(local=local, remote=remote))

    async def upload_dir(
        self,
        *,
        local: Path,
        remote: str,
        members: tuple[str, ...] | None = None,
    ) -> None:
        # The fake records a folder upload as a file upload. The tests read .remote.
        del members
        self.uploads.append(_FakeUpload(local=local, remote=remote))

    async def write_secret(
        self,
        *,
        secret: str,
        remote: str,
        mode: int = 0o600,
    ) -> None:
        del mode  # tested at the Host level, not via the fake
        self.secrets.append((secret, remote))

    async def aclose(self) -> None:
        self.aclose_calls += 1


@dataclass
class _FakeAPI:
    created_envs: list[dict[str, str] | None] = field(default_factory=list)
    created_secrets: list[dict[str, Secret] | None] = field(default_factory=list)
    created_expires_at: list[datetime | None] = field(default_factory=list)
    created_egress: list[str | None] = field(default_factory=list)
    deleted_ids: list[str] = field(default_factory=list)
    renewed: list[tuple[str, datetime | None]] = field(default_factory=list)
    get_host_responses: list[SandboxHostRecord] = field(default_factory=list)
    create_record: SandboxHostRecord | None = None
    create_raises: Exception | None = None
    # The next creates raise these, one each, before a create succeeds.
    create_refusals: list[Exception] = field(default_factory=list)
    delete_raises: Exception | None = None
    # For the attach() tests. The provider answers 404 for a host that Druks still holds.
    get_host_raises: Exception | None = None
    # What renew_host answers. The default answers the host with its lease capped.
    renew_record: SandboxHostRecord | None = None

    async def create_host(
        self,
        *,
        cpu: int | None = None,
        env: dict[str, str] | None = None,
        image: str | None = None,
        memory_gb: int | None = None,
        idempotency_key: str | None = None,
        expires_at: datetime | None = None,
        instance_type: str | None = None,
        provider: str | None = None,
        secrets: dict[str, Secret] | None = None,
        template: str | None = None,
        egress: str | None = None,
    ) -> SandboxHostRecord:
        self.created_envs.append(env)
        self.created_egress.append(egress)
        self.created_secrets.append(secrets)
        self.created_expires_at.append(expires_at)
        if self.create_raises:
            raise self.create_raises
        if self.create_refusals:
            raise self.create_refusals.pop(0)
        assert self.create_record, "test forgot to set create_record"
        return self.create_record

    async def get_host(self, host_id: str) -> SandboxHostRecord:
        if self.get_host_raises:
            raise self.get_host_raises
        if len(self.get_host_responses) > 1:
            return self.get_host_responses.pop(0)
        if self.get_host_responses:
            return self.get_host_responses[0]
        raise AssertionError("get_host_responses empty")

    async def delete_host(self, host_id: str) -> None:
        self.deleted_ids.append(host_id)
        if self.delete_raises:
            raise self.delete_raises

    async def renew_host(
        self,
        host_id: str,
        *,
        expires_at: datetime | None = None,
    ) -> SandboxHostRecord:
        self.renewed.append((host_id, expires_at))
        return self.renew_record or _record(host_id=host_id)


def _record(
    status: str = "active",
    host_id: str = "host-xyz",
    last_error: str = "",
    provider: str = "exe.dev",
    expires_at: datetime | None = None,
) -> SandboxHostRecord:
    # Drukbox caps the lease of a host at its maximum lifetime, here an hour.
    expires_at = expires_at or datetime.now(UTC) + timedelta(hours=1)
    return SandboxHostRecord(
        id=host_id,
        name="x",
        service_account="admin",
        status=status,
        provider=provider,
        image="ghcr.io/.../sandbox:test",
        external_ssh_host=f"{host_id}.ts.net",
        external_ssh_port=22,
        ssh_username="root",
        internal_ssh_host=None,
        known_hosts="ssh-ed25519 AAAA\n",
        tailscale_device_id="dev-123",
        private_key=None,
        last_error=last_error,
        created_at="2026-05-28T12:00:00+00:00",
        updated_at="2026-05-28T12:00:00+00:00",
        activated_at="2026-05-28T12:00:02+00:00",
        expires_at=expires_at.isoformat(),
        instance_type=None,
        disk_gb=None,
        egress="all",
    )


# test_sandbox_host.py runs the real ``Host.upload_file`` and ``Host.write_secret``.
# The fake records the calls.


async def test_push_writes_one_credential_file():
    sandbox = _FakeSandbox()

    await credentials.push(
        sandbox,  # type: ignore[arg-type]
        Credentials(home=(HomeFile(".claude/.credentials.json", "{}"),)),
    )

    assert sandbox.uploads == []
    assert sandbox.secrets == [("{}", "/root/.claude/.credentials.json")]


async def test_push_writes_every_credential_file():
    sandbox = _FakeSandbox()

    await credentials.push(
        sandbox,  # type: ignore[arg-type]
        Credentials(
            home=(
                HomeFile(".claude/.credentials.json", '{"claude": 1}'),
                HomeFile(".codex/auth.json", '{"codex": 1}'),
            ),
        ),
    )

    assert sandbox.uploads == []
    assert set(sandbox.secrets) == {
        ('{"claude": 1}', "/root/.claude/.credentials.json"),
        ('{"codex": 1}', "/root/.codex/auth.json"),
    }


async def test_push_copies_a_host_file_under_user_home(tmp_path: Path):
    sandbox = _FakeSandbox()
    sandbox.ssh_username = "exedev"  # non-root → /home/exedev
    config = tmp_path / "config.toml"
    config.write_text("[plugins]\n")

    await credentials.push(
        sandbox,  # type: ignore[arg-type]
        Credentials(home=(HomeCopy(".codex/config.toml", config),)),
    )

    assert sandbox.uploads[0].remote == "/home/exedev/.codex/config.toml"


async def test_push_skips_a_host_file_that_is_absent(tmp_path: Path):
    sandbox = _FakeSandbox()

    await credentials.push(
        sandbox,  # type: ignore[arg-type]
        Credentials(home=(HomeCopy(".codex/config.toml", tmp_path / "does-not-exist.toml"),)),
    )

    assert sandbox.uploads == []


async def test_push_copies_a_host_tree_recursively(tmp_path: Path):
    sandbox = _FakeSandbox()
    sandbox.ssh_username = "exedev"
    plugins = tmp_path / "plugins" / "cache"
    plugins.mkdir(parents=True)
    (plugins / "notion").mkdir()

    await credentials.push(
        sandbox,  # type: ignore[arg-type]
        Credentials(
            home=(
                HomeCopy(".claude/plugins/cache", plugins),
                HomeCopy(".claude/plugins/marketplaces", tmp_path / "missing"),  # skipped
            ),
        ),
    )

    assert [upload.remote for upload in sandbox.uploads] == ["/home/exedev/.claude/plugins/cache"]


async def test_clone_runs_plain_clone_fetch_and_checkout():
    sandbox = _FakeSandbox()

    await repo.clone(
        sandbox,  # type: ignore[arg-type]
        repo_url="https://github.com/owner/repo.git",
        ref="feature/branch",
    )

    # Exactly one SSH call.
    assert len(sandbox.exec_log) == 1
    command, _ = sandbox.exec_log[0]
    assert command[0] == "sh"
    body = command[2]
    # No token anywhere. The credential helper owns auth. The origin remote stays
    # token-free, which lets a rotation work in place.
    assert "TOKEN=" not in body
    assert "x-access-token" not in body
    assert "/work/github-token" not in body
    # The workspace root is per user. The fake connects as root, which gives /root/work.
    assert "mkdir -p /root/work" in body
    # Plain clone of the unmodified URL.
    assert "git clone https://github.com/owner/repo.git" in body
    assert f"cd {layout.get_repo_root('root')}" in body
    assert "git fetch origin feature/branch" in body
    # A NAMED local branch, not a detached HEAD. The plain ``git push`` of the
    # implementer (push.default current) then lands on the PR branch.
    assert "git checkout -B feature/branch FETCH_HEAD" in body
    assert "git config push.default current" in body


async def test_clone_uses_custom_target_path():
    sandbox = _FakeSandbox()

    await repo.clone(
        sandbox,  # type: ignore[arg-type]
        repo_url="https://github.com/owner/repo.git",
        ref="main",
        target_path="/srv/checkouts/x",
    )

    command, _ = sandbox.exec_log[0]
    assert "mkdir -p /srv/checkouts" in command[2]
    assert "/srv/checkouts/x" in command[2]


async def test_clone_raises_exec_failed_on_clone_failure():
    sandbox = _FakeSandbox()
    sandbox.exec_results = {0: subprocess.CompletedProcess([], 128, "", "fatal: not found")}

    with pytest.raises(ExecFailed) as raised:
        await repo.clone(
            sandbox,  # type: ignore[arg-type]
            repo_url="https://github.com/owner/missing.git",
            ref="main",
        )

    assert "git clone https://github.com/owner/missing.git@main failed" in str(raised.value)


async def test_clone_failure_message_omits_ref_when_none():
    sandbox = _FakeSandbox()
    sandbox.exec_results = {0: subprocess.CompletedProcess([], 128, "", "fatal: not found")}

    with pytest.raises(ExecFailed) as raised:
        await repo.clone(
            sandbox,  # type: ignore[arg-type]
            repo_url="https://github.com/owner/missing.git",
            ref=None,
        )

    assert "git clone https://github.com/owner/missing.git failed" in str(raised.value)
    assert "@None" not in str(raised.value)


async def test_clone_redacts_token_from_error_output():
    sandbox = _FakeSandbox()
    sandbox.exec_results = {
        0: subprocess.CompletedProcess(
            [],
            128,
            "",
            "fatal: could not read from https://x-access-token:gho_secret@github.com/x.git",
        )
    }

    with pytest.raises(ExecFailed) as raised:
        await repo.clone(
            sandbox,  # type: ignore[arg-type]
            repo_url="https://github.com/x/x.git",
            ref="main",
        )

    assert "gho_secret" not in str(raised.value)
    assert "<redacted>" in str(raised.value)


async def test_clone_rejects_non_github_urls():
    sandbox = _FakeSandbox()

    with pytest.raises(ValueError, match="github.com"):
        await repo.clone(
            sandbox,  # type: ignore[arg-type]
            repo_url="https://gitlab.example.com/owner/repo.git",
            ref="main",
        )


async def test_ensure_clones_when_repo_absent():
    sandbox = _FakeSandbox()
    # Exec 0 is the `test -d` probe. Its failure means that the repo is absent.
    sandbox.exec_results = {0: subprocess.CompletedProcess([], 1, "", "")}

    await repo.ensure(
        sandbox,  # type: ignore[arg-type]
        repo_url="https://github.com/owner/repo.git",
        ref="main",
    )

    # The first call probes the repo. The second is the clone chain.
    probe, _ = sandbox.exec_log[0]
    assert probe == ["test", "-d", f"{layout.get_repo_root('root')}/.git"]
    clone_command, _ = sandbox.exec_log[1]
    assert "git clone https://github.com/owner/repo.git" in clone_command[2]


async def test_ensure_fetches_and_checks_out_when_repo_present():
    sandbox = _FakeSandbox()  # default returncode 0 → probe says present

    await repo.ensure(
        sandbox,  # type: ignore[arg-type]
        repo_url="https://github.com/owner/repo.git",
        ref="feature/x",
    )

    # The probe, then one fetch and checkout chain. No clone.
    assert sandbox.exec_log[0][0] == ["test", "-d", f"{layout.get_repo_root('root')}/.git"]
    body = sandbox.exec_log[1][0][2]
    assert "git clone" not in body
    assert f"cd {layout.get_repo_root('root')}" in body
    assert "git fetch origin feature/x" in body
    # -fB discards the drift of a warm VM AND points the named local branch again.
    assert "git checkout -fB feature/x FETCH_HEAD" in body
    assert "git config push.default current" in body


async def test_ensure_present_with_ref_none_is_a_noop():
    sandbox = _FakeSandbox()  # probe says present

    await repo.ensure(
        sandbox,  # type: ignore[arg-type]
        repo_url="https://github.com/owner/refrepo.git",
        ref=None,
        target_path="/work/related/refrepo",
    )

    # Only the probe ran. No fetch and no clone.
    assert len(sandbox.exec_log) == 1
    assert sandbox.exec_log[0][0][0] == "test"


async def test_ensure_raises_exec_failed_on_fetch_failure():
    sandbox = _FakeSandbox()
    # The probe passes (present). The fetch and checkout fail.
    sandbox.exec_results = {1: subprocess.CompletedProcess([], 128, "", "fatal: bad ref")}

    with pytest.raises(ExecFailed, match="git fetch/checkout"):
        await repo.ensure(
            sandbox,  # type: ignore[arg-type]
            repo_url="https://github.com/owner/repo.git",
            ref="nope",
        )


@pytest.fixture
def patched_real_sandbox(monkeypatch: pytest.MonkeyPatch) -> list[_FakeSandbox]:
    built: list[_FakeSandbox] = []

    def make_sandbox(*, record: SandboxHostRecord) -> _FakeSandbox:
        fake = _FakeSandbox(host_id=record.id)
        built.append(fake)
        return fake

    # Patch both places. client.py constructs the Host, which the lifecycle tests fake.
    # host.py holds the real class.
    monkeypatch.setattr("druks.sandbox.client.Host", make_sandbox)
    monkeypatch.setattr("druks.sandbox.host.Host", make_sandbox)
    return built


@pytest.fixture
def patched_sandbox_api(monkeypatch: pytest.MonkeyPatch) -> list[_FakeAPI]:
    """Stub ``Client._api`` with the last fake that a test appended. The stub of
    ``aclose`` does nothing, because the fake has no HTTP to close."""
    apis: list[_FakeAPI] = []

    def _fake_api(self: object) -> _FakeAPI:
        del self
        assert apis, "test did not register a _FakeAPI before triggering the client"
        return apis[-1]

    async def _fake_aclose(self: object) -> None:  # _FakeAPI.aclose hook
        del self

    monkeypatch.setattr("druks.sandbox.client.Client._api", _fake_api)
    monkeypatch.setattr(_FakeAPI, "aclose", _fake_aclose, raising=False)
    return apis


async def test_acquire_uploads_helper_and_closes_ssh_without_releasing(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    async with sandbox_client.acquire(machine=NO_MACHINE) as sandbox:
        assert sandbox.id == "host-xyz"

    # Drukbox gets a fixed lease with the host. It then reaps the host if the worker
    # dies mid-run. Druks has no reconciler of its own.
    [expires_at] = api.created_expires_at
    assert expires_at
    remaining = (expires_at - datetime.now(UTC)).total_seconds()
    assert 0 < remaining <= SANDBOX_HOST_LEASE_SECONDS

    fake = patched_real_sandbox[0]
    assert any(upload.remote.endswith("/druks-sandbox") for upload in fake.uploads), (
        "expected druks-sandbox helper upload"
    )
    # acquire closes the SSH connection on exit. It does NOT release the provider host.
    assert fake.aclose_calls == 1
    assert api.deleted_ids == []


async def test_acquire_releases_host_when_helper_upload_fails(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """A raise between ``create_host`` and the yield releases the host. The caller never
    learns the id."""

    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    async def _fake_upload(sandbox: object) -> None:
        raise RuntimeError("helper upload failed")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("druks.sandbox.client._upload_helper_script", _fake_upload)
        with pytest.raises(RuntimeError, match="helper upload failed"):
            async with sandbox_client.acquire(machine=NO_MACHINE):
                pass

    assert api.deleted_ids == ["host-xyz"], (
        "The helper upload failed after create_host. "
        "acquire must roll back the host that it created."
    )
    assert (await _get_box()).ended_at


@pytest.mark.parametrize(
    "sdk_error",
    [
        pytest.param(SandboxProvisioningError("provider timed out"), id="provisioning"),
        pytest.param(SandboxUnavailableError("exe.dev transport failed"), id="unavailable"),
    ],
)
async def test_acquire_translates_transient_create_failures(
    sdk_error: Exception,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """A 502 or 503 from ``create_host`` becomes the transient harness error,
    with the SDK error as its cause."""
    api = _FakeAPI(create_raises=sdk_error)
    patched_sandbox_api.append(api)

    with pytest.raises(HarnessSandboxProvisioningError) as raised:
        async with sandbox_client.acquire(machine=NO_MACHINE):
            pass

    error = raised.value
    assert error.code == "sandbox_provisioning"
    assert error.retry is Retry.TRANSIENT
    # The error inherits the schedule from HarnessSandboxError. It declares none of its own.
    assert error.retry_delays == (60, 300)
    assert error.__cause__ is sdk_error


async def test_acquire_waits_while_the_provider_is_full_or_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """The client retries a create that the provider refuses at its host limit, or while it
    is unavailable for a moment, after the Retry-After. The run shows the wait as its
    phase."""
    refusals = [
        SandboxCapacityError("provider at host limit", retry_after=0),
        SandboxProviderUnavailableError("exe.dev API failed with status 502", retry_after=0),
    ]
    api = _FakeAPI(create_record=_record(), create_refusals=refusals)
    patched_sandbox_api.append(api)
    phases: list[str] = []

    async def _record_phase(phase: str) -> None:
        phases.append(phase)

    monkeypatch.setattr("druks.sandbox.client.set_run_phase", _record_phase)

    async with sandbox_client.acquire(machine=NO_MACHINE) as sandbox:
        assert sandbox.id == "host-xyz"

    assert len(api.created_expires_at) == 3
    assert phases == ["queued_for_vm", "queued_for_vm"]


_ENTRIES = {
    "anthropic": Secret(
        "sk-real",
        host="api.anthropic.com",
        auth_variable="ANTHROPIC_API_KEY",
        auth_header="x-api-key",
        auth_prefix="",
    )
}


async def test_acquire_hands_the_entries_to_drukbox(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    async with sandbox_client.acquire(machine=NO_MACHINE, secrets=_ENTRIES):
        pass

    assert api.created_secrets == [_ENTRIES]
    # The VM gets a placeholder from Drukbox. Druks writes no key into it.
    assert patched_real_sandbox[0].secrets == []


async def test_provision_hands_the_entries_to_drukbox(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    host = await sandbox_client.provision(machine=NO_MACHINE, secrets=_ENTRIES)

    assert host.id == "host-xyz"
    assert api.created_secrets == [_ENTRIES]


async def test_ephemeral_hands_the_entries_to_drukbox_and_releases(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    async with sandbox_client.ephemeral(machine=NO_MACHINE, secrets=_ENTRIES):
        pass

    assert api.created_secrets == [_ENTRIES]
    assert api.deleted_ids == ["host-xyz"]


async def test_provision_asks_drukbox_for_the_egress(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    await sandbox_client.provision(machine=NO_MACHINE, egress="public")

    assert api.created_egress == ["public"]


async def test_ephemeral_asks_drukbox_for_the_egress(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    async with sandbox_client.ephemeral(machine=NO_MACHINE, egress="public"):
        pass

    assert api.created_egress == ["public"]


@pytest.mark.parametrize(
    "sdk_error",
    [
        pytest.param(SandboxValidationError("unknown secret service"), id="422"),
        pytest.param(SandboxConflictError("secrets need the secrets proxy"), id="409"),
    ],
)
async def test_acquire_refuses_entries_drukbox_rejects(
    sdk_error: Exception,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """Drukbox refuses the entries. The call fails on that answer. No second attempt runs
    without them. No key reaches a VM."""
    api = _FakeAPI(create_raises=sdk_error)
    patched_sandbox_api.append(api)

    with pytest.raises(type(sdk_error)) as raised:
        async with sandbox_client.acquire(machine=NO_MACHINE, secrets=_ENTRIES):
            pass

    assert raised.value is sdk_error
    assert api.created_secrets == [_ENTRIES]
    assert patched_real_sandbox == []


async def test_acquire_passes_through_fatal_create_failure(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """A fatal SDK failure passes through untouched and never enters the retry path."""
    fatal = SandboxAuthError("token revoked")
    api = _FakeAPI(create_raises=fatal)
    patched_sandbox_api.append(api)

    with pytest.raises(SandboxAuthError) as raised:
        async with sandbox_client.acquire(machine=NO_MACHINE):
            pass

    assert raised.value is fatal
    # Drukbox created no host. Nothing needs a rollback.
    assert api.deleted_ids == []


async def test_acquire_classifies_setup_reachability_failure_after_rollback(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """The client rolls back a host that never becomes reachable during setup. It raises
    a transient provisioning failure."""
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)
    unreachable = SandboxUnreachable("failed to write /root/.gitconfig")

    async def _fake_upload(sandbox: object) -> None:
        raise unreachable

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("druks.sandbox.client._upload_helper_script", _fake_upload)
        with pytest.raises(HarnessSandboxProvisioningError) as raised:
            async with sandbox_client.acquire(machine=NO_MACHINE):
                pass

    assert raised.value.code == "sandbox_provisioning"
    assert raised.value.__cause__ is unreachable
    # Rollback still happened despite the reclassification.
    assert api.deleted_ids == ["host-xyz"]


async def test_acquire_setup_cancellation_propagates_unclassified(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """A cancel during setup rolls the host back. The client never reclassifies it as a
    provisioning failure, because the run stops and never retries."""
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)

    async def _fake_upload(sandbox: object) -> None:
        raise asyncio.CancelledError

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("druks.sandbox.client._upload_helper_script", _fake_upload)
        with pytest.raises(asyncio.CancelledError):
            async with sandbox_client.acquire(machine=NO_MACHINE):
                pass

    assert api.deleted_ids == ["host-xyz"]


async def test_attach_translates_unavailable_lookup_failure(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """A 503 on lookup is a transient provisioning failure. A 404 stays ``HostGone``."""
    unavailable = SandboxUnavailableError("exe.dev transport failed")
    api = _FakeAPI(create_record=None, get_host_raises=unavailable)
    patched_sandbox_api.append(api)

    with pytest.raises(HarnessSandboxProvisioningError) as raised:
        async with sandbox_client.attach(host_id="host-xyz"):
            pass

    assert raised.value.code == "sandbox_provisioning"
    assert raised.value.__cause__ is unavailable


async def test_attach_returns_sandbox(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):

    api = _FakeAPI(
        create_record=None,
        get_host_responses=[_record(status="active")],
    )
    patched_sandbox_api.append(api)

    async with sandbox_client.attach(host_id="host-xyz") as sandbox:
        assert sandbox.id == "host-xyz"

    # attach does not release.
    assert api.deleted_ids == []


async def test_attach_raises_host_gone_on_not_found(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(
        create_record=None,
        get_host_raises=SandboxNotFoundError("host-xyz not found"),
    )
    patched_sandbox_api.append(api)

    with pytest.raises(HostGone):
        async with sandbox_client.attach(host_id="host-xyz"):
            pass


async def test_release_calls_sdk_delete(druks_db, patched_sandbox_api: list[_FakeAPI]):

    api = _FakeAPI(create_record=None)
    patched_sandbox_api.append(api)

    await sandbox_client.release(host_id="host-xyz")

    assert api.deleted_ids == ["host-xyz"]


async def test_release_swallows_sdk_delete_failure(
    druks_db,
    patched_sandbox_api: list[_FakeAPI],
):

    # release never raises. The caller is done with the host.
    api = _FakeAPI(
        create_record=None,
        delete_raises=RuntimeError("provider 503"),
    )
    patched_sandbox_api.append(api)

    await sandbox_client.release(host_id="host-xyz")

    assert api.deleted_ids == ["host-xyz"]


_MACHINES = Sandbox(
    provider="exe.dev",
    machines={
        "big": Machine(provider="docker-sbx", cpu=8, memory_gb=16),
        "hetzner-big": Machine(provider="hetzner", instance_type="cx42"),
    },
    machine="big",
)


async def _get_box() -> SandboxBox:
    return await db_session().scalar(
        select(SandboxBox)
        .where(SandboxBox.host_id == "host-xyz")
        .execution_options(populate_existing=True)
    )


@pytest.mark.parametrize(
    ("machine", "recorded"),
    [
        pytest.param(_MACHINES.get_machine(), ("big", "docker-sbx", "", 8, 16), id="default"),
        pytest.param(
            _MACHINES.get_machine(machine="hetzner-big"),
            ("hetzner-big", "hetzner", "cx42", None, None),
            id="named",
        ),
        pytest.param(
            _MACHINES.get_machine(provider="docker"), ("", "docker", "", None, None), id="provider"
        ),
    ],
)
async def test_acquire_records_the_box_on_its_machine(
    machine: Machine,
    recorded: tuple,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    # Drukbox makes the box on the provider that Druks names.
    record = _record(provider=recorded[1])
    api = _FakeAPI(create_record=record)
    patched_sandbox_api.append(api)

    async with sandbox_client.acquire(machine=machine):
        pass

    box = await _get_box()
    assert (box.machine, box.provider, box.instance_type, box.cpu, box.memory_gb) == recorded
    assert box.expires_at == datetime.fromisoformat(record.expires_at)
    assert not box.run_id
    assert not box.ended_at


async def test_the_box_starts_when_druks_asks_for_it(
    monkeypatch: pytest.MonkeyPatch,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """The time that Drukbox takes to make the box counts."""
    api = _FakeAPI(create_record=_record())
    patched_sandbox_api.append(api)
    create_host = api.create_host
    provisioned_at = datetime.now(UTC) + timedelta(minutes=3)

    async def slow_create_host(**fields):
        record = await create_host(**fields)
        monkeypatch.setattr(Base, "utc_now", lambda: provisioned_at)
        return record

    api.create_host = slow_create_host

    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass

    asked_at = api.created_expires_at[0] - timedelta(seconds=SANDBOX_HOST_LEASE_SECONDS)
    assert (await _get_box()).started_at == asked_at


async def test_the_box_records_the_provider_that_drukbox_chose(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    patched_sandbox_api.append(_FakeAPI(create_record=_record(provider="exe.dev")))

    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass

    assert (await _get_box()).provider == "exe.dev"


async def test_a_retry_that_gets_the_same_box_back_keeps_its_first_row(
    monkeypatch: pytest.MonkeyPatch,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record())
    patched_sandbox_api.append(api)
    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass
    first = await _get_box()
    started_at, expires_at = first.started_at, first.expires_at
    later = datetime.now(UTC) + timedelta(minutes=10)
    monkeypatch.setattr(Base, "utc_now", lambda: later)
    api.create_record = _record(expires_at=later + timedelta(hours=1))

    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass

    [box] = await db_session().scalars(select(SandboxBox).execution_options(populate_existing=True))
    assert (box.started_at, box.expires_at) == (started_at, expires_at)


async def test_the_box_of_a_run_outlives_the_run(
    monkeypatch: pytest.MonkeyPatch,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    patched_sandbox_api.append(_FakeAPI(create_record=_record()))
    await seed_run(db_session(), kind=Summarize.kind, run_id="run-1")
    monkeypatch.setattr(DBOS, "workflow_id", "run-1")

    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass

    assert (await _get_box()).run_id == "run-1"
    await db_session().execute(delete(Run).where(Run.id == "run-1"))
    assert not (await _get_box()).run_id


async def test_a_workflow_that_is_not_a_run_gives_its_box_no_run(
    monkeypatch: pytest.MonkeyPatch,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    patched_sandbox_api.append(_FakeAPI(create_record=_record()))
    monkeypatch.setattr(DBOS, "workflow_id", "chat-delivery")

    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass

    assert not (await _get_box()).run_id


async def test_a_renewal_moves_the_expiry_of_the_box_to_the_lease_that_drukbox_stored(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    renewed = _record(expires_at=datetime.now(UTC) + timedelta(hours=2))
    patched_sandbox_api.append(_FakeAPI(create_record=_record(), renew_record=renewed))
    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass

    await sandbox_client.set_expiry(
        host_id="host-xyz", expires_at=datetime.now(UTC) + timedelta(hours=5)
    )

    assert (await _get_box()).expires_at == datetime.fromisoformat(renewed.expires_at)


async def test_a_renewal_after_the_release_keeps_the_expiry(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    renewed = _record(expires_at=datetime.now(UTC) + timedelta(hours=2))
    patched_sandbox_api.append(_FakeAPI(create_record=_record(), renew_record=renewed))
    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass
    await sandbox_client.release(host_id="host-xyz")
    expires_at = (await _get_box()).expires_at

    await sandbox_client.set_expiry(host_id="host-xyz", expires_at=datetime.now(UTC))

    assert (await _get_box()).expires_at == expires_at


async def test_a_release_ends_the_box(
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    patched_sandbox_api.append(_FakeAPI(create_record=_record()))
    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass

    await sandbox_client.release(host_id="host-xyz")

    box = await _get_box()
    assert box.started_at <= box.ended_at <= datetime.now(UTC)
    assert box.ended_at < box.expires_at


async def test_a_second_release_keeps_the_end_of_the_box(
    monkeypatch: pytest.MonkeyPatch,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    patched_sandbox_api.append(_FakeAPI(create_record=_record()))
    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass
    await sandbox_client.release(host_id="host-xyz")
    ended_at = (await _get_box()).ended_at
    later = datetime.now(UTC) + timedelta(minutes=10)
    monkeypatch.setattr(Base, "utc_now", lambda: later)

    await sandbox_client.release(host_id="host-xyz")

    assert (await _get_box()).ended_at == ended_at


async def test_a_box_released_after_its_lease_ends_at_its_expiry(
    monkeypatch: pytest.MonkeyPatch,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """Drukbox reaped the box at the end of its lease, before Druks released it."""
    patched_sandbox_api.append(_FakeAPI(create_record=_record()))
    async with sandbox_client.acquire(machine=NO_MACHINE):
        pass
    later = datetime.now(UTC) + timedelta(hours=2)
    monkeypatch.setattr(Base, "utc_now", lambda: later)

    await sandbox_client.release(host_id="host-xyz")

    box = await _get_box()
    assert box.ended_at == box.expires_at


async def _identity() -> SandboxIdentity:
    await seed_run(db_session(), kind=Summarize.kind, run_id="run-1")
    subscription = await connect_provider(
        AnthropicProvider, {"claudeAiOauth": {"accessToken": "test-token"}}
    )
    identity, _ = await SandboxIdentity.create(
        db_session(),
        account_id=(await Account.get_for_run(db_session(), None)).id,
        run_id="run-1",
        scoped_to="workflow",
        secret_refs=[SecretRef(name="anthropic", secret_id=subscription.id)],
        secrets_hash="",
    )
    return identity


async def test_acquire_binds_the_identity_to_the_box(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)
    identity = await _identity()

    async with sandbox_client.acquire(machine=NO_MACHINE, identity=identity):
        pass

    assert identity.host_id == "host-xyz"
    assert not identity.revoked_at


async def test_a_failed_create_revokes_the_unbound_identity(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_raises=SandboxProvisioningError("create timed out"))
    patched_sandbox_api.append(api)
    identity = await _identity()

    with pytest.raises(HarnessSandboxProvisioningError):
        async with sandbox_client.acquire(machine=NO_MACHINE, identity=identity):
            pass

    assert identity.revoked_at
    assert not identity.host_id


async def test_a_failed_setup_revokes_the_bound_identity(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    api = _FakeAPI(create_record=_record(status="active"))
    patched_sandbox_api.append(api)
    identity = await _identity()

    async def _fake_upload(sandbox: object) -> None:
        raise SandboxUnreachable("failed to write /root/.gitconfig")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("druks.sandbox.client._upload_helper_script", _fake_upload)
        with pytest.raises(HarnessSandboxProvisioningError):
            async with sandbox_client.acquire(machine=NO_MACHINE, identity=identity):
                pass

    await db_session().refresh(identity)
    assert identity.host_id == "host-xyz"
    assert identity.revoked_at
    assert api.deleted_ids == ["host-xyz"]


async def test_release_revokes_the_boxs_identity(druks_db, patched_sandbox_api: list[_FakeAPI]):
    api = _FakeAPI(create_record=None)
    patched_sandbox_api.append(api)
    identity = await _identity()
    await identity.bind("host-xyz")

    await sandbox_client.release(host_id="host-xyz")

    await db_session().refresh(identity)
    assert identity.revoked_at
    assert api.deleted_ids == ["host-xyz"]


async def test_attach_reuses_a_bound_box_without_the_bearer(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """A process that reattaches never held the bearer. The box keeps its identity."""
    api = _FakeAPI(get_host_responses=[_record(status="active")])
    patched_sandbox_api.append(api)
    identity = await _identity()
    await identity.bind("host-xyz")

    async with sandbox_client.attach(host_id="host-xyz") as host:
        assert host.id == "host-xyz"

    await db_session().refresh(identity)
    assert identity.is_live


async def test_resume_reattaches_the_box_and_releases_it_on_exit(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """A replay resumes the box that a crashed attempt left behind. The exit releases
    the box and revokes its identity, like an ephemeral box."""
    api = _FakeAPI(get_host_responses=[_record(status="active")])
    patched_sandbox_api.append(api)
    identity = await _identity()
    await identity.bind("host-xyz")

    async with sandbox_client.resume(host_id="host-xyz") as host:
        assert host.id == "host-xyz"
        assert api.deleted_ids == []

    assert api.deleted_ids == ["host-xyz"]
    await db_session().refresh(identity)
    assert not identity.is_live


async def test_a_gone_box_loses_its_identity_and_the_retry_provisions_anew(
    druks_db,
    patched_real_sandbox: list[_FakeSandbox],
    patched_sandbox_api: list[_FakeAPI],
):
    """The identity outlived its box. The reattach revokes the identity and fails as
    transient. The retry then finds no identity and provisions anew."""
    api = _FakeAPI(get_host_raises=SandboxNotFoundError("host-xyz not found"))
    patched_sandbox_api.append(api)
    identity = await _identity()
    await identity.bind("host-xyz")

    with pytest.raises(HarnessSandboxProvisioningError):
        await sandbox_client.reattach(host_id="host-xyz")

    await db_session().refresh(identity)
    assert not identity.is_live
    assert not await SandboxIdentity.lookup(
        db_session(),
        account_id=(await Account.get_for_run(db_session(), None)).id,
        run_id="run-1",
        scoped_to="workflow",
        secret_refs=identity.secret_refs,
    )


async def test_set_expiry_forwards_expires_at_to_sdk_renew(
    patched_sandbox_api: list[_FakeAPI],
):
    """Chat renews its box on each turn. The expiry goes to the SDK renew unchanged. The
    VM stays up."""
    api = _FakeAPI(create_record=None)
    patched_sandbox_api.append(api)
    expires_at = datetime.now(UTC) + timedelta(seconds=90)

    await sandbox_client.set_expiry(host_id="host-xyz", expires_at=expires_at)

    assert api.renewed == [("host-xyz", expires_at)]
    assert api.deleted_ids == []
