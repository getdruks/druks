from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import druks.workflows as sdk
import pytest
from conftest import connect_provider
from drukbox_sdk import Secret
from druks.accounts.models import Account
from druks.db import db_session
from druks.harnesses.providers import AnthropicProvider
from druks.sandbox.constants import WORKFLOW_HOST_LEASE_SECONDS
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.settings import Machine
from druks.testing import seed_run
from druks.workflows import Workflow
from druks_field_notes.workflows import Summarize


def _config(secrets: dict[str, Secret], secrets_hash: str = "") -> SimpleNamespace:
    return SimpleNamespace(secrets=secrets, secret_refs=[], secrets_hash=secrets_hash)


_ENTRY = Secret(
    "sk-real",
    host="api.anthropic.com",
    auth_variable="ANTHROPIC_API_KEY",
    auth_header="x-api-key",
    auth_prefix="",
)
_NONE = _config({})
_ANTHROPIC = _config({"anthropic": _ENTRY}, "anthropic.20260907T110000")


@dataclass
class _FakeSandbox:
    id: str
    expires_at: datetime


class _FakeSandboxClient:
    def __init__(
        self, *, lease: timedelta = timedelta(seconds=WORKFLOW_HOST_LEASE_SECONDS)
    ) -> None:
        self.lease = lease
        self.provisions: list[str] = []
        self.secrets: list[dict[str, Secret]] = []
        self.released: list[str] = []
        self.reattached: list[str] = []

    async def provision(
        self,
        *,
        machine: Machine,
        idempotency_key: str,
        secrets: dict[str, Secret],
        template: str | None,
        identity: object = None,
        lease_seconds: int,
        env: dict[str, str] | None = None,
    ) -> _FakeSandbox:
        assert lease_seconds == WORKFLOW_HOST_LEASE_SECONDS
        assert template == "template"
        self.provisions.append(idempotency_key)
        self.secrets.append(secrets)
        host_id = f"host-{len(self.provisions)}"
        return _FakeSandbox(id=host_id, expires_at=datetime.now(UTC) + self.lease)

    async def release(self, *, host_id: str) -> None:
        self.released.append(host_id)

    async def reattach(self, *, host_id: str) -> _FakeSandbox:
        self.reattached.append(host_id)
        return _FakeSandbox(id=host_id, expires_at=datetime.now(UTC) + self.lease)


def _warm_workflow(*, reuse: bool = True) -> Workflow:
    # __new__ skips __init__ and __init_subclass__. The test then runs the host logic
    # without DBOS. It sets only what _lease_host reads.
    flow = Workflow.__new__(Workflow)
    flow.steps_reuse_sandbox = reuse
    flow._host = None
    flow._rig = None
    flow._subject = None
    flow._workflow_id = "wf-1"
    flow.account_id = None
    return flow


@pytest.mark.asyncio
async def test_warm_host_reused_while_lease_covers_another_call(monkeypatch):
    """Each call reuses a warm host with lease to spare. The workflow never provisions it
    again."""
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    flow = _warm_workflow()

    first = await flow._lease_host(_NONE, [], {})
    second = await flow._lease_host(_NONE, [], {})

    assert first == second == "host-1"
    assert fake.provisions == ["wf-1:workflow"]
    assert fake.released == []


@pytest.mark.asyncio
async def test_warm_host_near_expiry_stays_available_for_renewal(monkeypatch):
    fake = _FakeSandboxClient(lease=timedelta(seconds=30))
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    flow = _warm_workflow()

    first = await flow._lease_host(_NONE, [], {})
    second = await flow._lease_host(_NONE, [], {})

    assert first == second == "host-1"
    assert fake.released == []
    assert fake.provisions == ["wf-1:workflow"]


@pytest.mark.asyncio
async def test_warm_host_keeps_its_entries_across_calls(monkeypatch):
    """A call with the same entries keeps the host that holds those entries."""
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    flow = _warm_workflow()

    first = await flow._lease_host(_ANTHROPIC, [], {})
    second = await flow._lease_host(_config({"anthropic": _ENTRY}, _ANTHROPIC.secrets_hash), [], {})

    assert first == second == "host-1"
    assert fake.provisions == ["wf-1:workflow:anthropic.20260907T110000"]
    assert fake.secrets == [{"anthropic": _ENTRY}]
    assert fake.released == []


@pytest.mark.asyncio
async def test_warm_host_rotates_when_a_call_needs_other_entries(monkeypatch):
    """A host holds only the entries that it started with. A call that needs other
    entries gets a fresh host under a new provisioning key."""
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    flow = _warm_workflow()

    first = await flow._lease_host(_ANTHROPIC, [], {})
    second = await flow._lease_host(_NONE, [], {})

    assert first == "host-1"
    assert second == "host-2"
    assert fake.released == ["host-1"]
    assert fake.provisions == ["wf-1:workflow:anthropic.20260907T110000", "wf-1:workflow"]
    assert fake.secrets == [{"anthropic": _ENTRY}, {}]


@pytest.mark.asyncio
async def test_provisioning_key_names_the_pasted_key(monkeypatch):
    """A replay after a crash starts with no held host and presents its key again.
    The same pasted key finds the host. A replaced key asks for a fresh host."""
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    replaced = _config({"anthropic": _ENTRY}, "anthropic.20260907T120000")

    await _warm_workflow()._lease_host(_ANTHROPIC, [], {})
    await _warm_workflow()._lease_host(_ANTHROPIC, [], {})
    await _warm_workflow()._lease_host(replaced, [], {})

    assert fake.provisions == [
        "wf-1:workflow:anthropic.20260907T110000",
        "wf-1:workflow:anthropic.20260907T110000",
        "wf-1:workflow:anthropic.20260907T120000",
    ]


@pytest.mark.asyncio
async def test_no_warm_host_when_reuse_disabled(monkeypatch):
    """Without steps_reuse_sandbox, each call gets its own throwaway VM. The workflow
    never provisions or holds one."""
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    flow = _warm_workflow(reuse=False)

    assert not await flow._lease_host(_NONE, [], {})
    assert fake.provisions == []


async def test_a_replay_finds_the_warm_box_through_its_identity(
    monkeypatch: pytest.MonkeyPatch, druks_db
) -> None:
    await seed_run(db_session(), kind=Summarize.kind, run_id="wf-1")
    subscription = await connect_provider(
        AnthropicProvider, {"claudeAiOauth": {"accessToken": "test-token"}}
    )
    secrets = [SecretRef(name="anthropic", secret_id=subscription.id)]
    identity, _ = await SandboxIdentity.create(
        db_session(),
        account_id=(await Account.get_for_run(db_session(), None)).id,
        run_id="wf-1",
        scoped_to="workflow",
        secret_refs=secrets,
        secrets_hash=subscription.id,
    )
    await identity.bind("host-crashed")
    client = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", client)
    flow = _warm_workflow()
    config = SimpleNamespace(secrets={}, secret_refs=secrets, secrets_hash=subscription.id)
    flow.account_id = identity.account_id

    assert await flow._lease_host(config, secrets, {}) == "host-crashed"

    assert client.reattached == ["host-crashed"]
    assert client.provisions == []


async def _two_refs() -> tuple[SecretRef, SecretRef]:
    await seed_run(db_session(), kind=Summarize.kind, run_id="wf-1")
    subscription = await connect_provider(
        AnthropicProvider, {"claudeAiOauth": {"accessToken": "test-token"}}
    )
    return (
        SecretRef(name="anthropic", secret_id=subscription.id),
        SecretRef(name="spare", secret_id=subscription.id),
    )


async def _warm_workflow_of_the_default_account() -> Workflow:
    flow = _warm_workflow()
    flow.account_id = (await Account.get_for_run(db_session(), None)).id
    return flow


async def test_warm_host_stays_when_a_call_names_the_same_secrets_in_another_order(
    monkeypatch: pytest.MonkeyPatch, druks_db
) -> None:
    """Neither the order of the secrets nor the order of the repos of one token counts."""
    anthropic, spare = await _two_refs()
    spare.resources = ["acme/api", "acme/web"]
    reordered = SecretRef(
        name="spare", secret_id=spare.secret_id, resources=["acme/web", "acme/api"]
    )
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    flow = await _warm_workflow_of_the_default_account()

    first = await flow._lease_host(_NONE, [anthropic, spare], {})
    second = await flow._lease_host(_NONE, [reordered, anthropic], {})

    assert first == second == "host-1"
    assert fake.released == []


async def test_a_fresh_warm_host_leaves_the_rig_of_the_run(
    monkeypatch: pytest.MonkeyPatch, druks_db
) -> None:
    """The rig holds none of the secrets of the box, so its caches stay for the next call."""
    anthropic, spare = await _two_refs()
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    flow = await _warm_workflow_of_the_default_account()
    rig_releases = []

    async def release() -> None:
        rig_releases.append("rig")

    flow._rig = SimpleNamespace(release=release)

    await flow._lease_host(_NONE, [anthropic], {})
    await flow._lease_host(_NONE, [spare], {})

    assert fake.released == ["host-1"]
    assert rig_releases == []


async def test_a_replay_releases_a_warm_box_that_holds_other_secrets(
    monkeypatch: pytest.MonkeyPatch, druks_db
) -> None:
    """The box of a crashed process holds the secrets of the call that made it. A retried
    call that names other secrets releases that box and gets a fresh one."""
    anthropic, spare = await _two_refs()
    flow = await _warm_workflow_of_the_default_account()
    identity, _ = await SandboxIdentity.create(
        db_session(),
        account_id=flow.account_id,
        run_id="wf-1",
        scoped_to="workflow",
        secret_refs=[anthropic],
        secrets_hash="",
    )
    await identity.bind("host-crashed")
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)

    assert await flow._lease_host(_NONE, [anthropic, spare], {}) == "host-1"

    assert fake.reattached == ["host-crashed"]
    assert fake.released == ["host-crashed"]
    assert set(fake.secrets[0]) == {"anthropic", "spare"}


async def test_a_replay_with_no_secrets_releases_the_warm_box_of_an_earlier_call(
    monkeypatch: pytest.MonkeyPatch, druks_db
) -> None:
    anthropic, _ = await _two_refs()
    flow = await _warm_workflow_of_the_default_account()
    identity, _ = await SandboxIdentity.create(
        db_session(),
        account_id=flow.account_id,
        run_id="wf-1",
        scoped_to="workflow",
        secret_refs=[anthropic],
        secrets_hash="",
    )
    await identity.bind("host-crashed")
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)

    assert await flow._lease_host(_NONE, [], {}) == "host-1"

    assert fake.released == ["host-crashed"]
    assert fake.secrets == [{}]


async def test_a_replay_releases_a_warm_box_that_was_made_for_another_key(
    monkeypatch: pytest.MonkeyPatch, druks_db
) -> None:
    anthropic, _ = await _two_refs()
    flow = await _warm_workflow_of_the_default_account()
    identity, _ = await SandboxIdentity.create(
        db_session(),
        account_id=flow.account_id,
        run_id="wf-1",
        scoped_to="workflow",
        secret_refs=[anthropic],
        secrets_hash=_ANTHROPIC.secrets_hash,
    )
    await identity.bind("host-crashed")
    fake = _FakeSandboxClient()
    monkeypatch.setattr(sdk, "sandbox_client", fake)
    replaced = _config({"anthropic": _ENTRY}, "anthropic.20260907T120000")

    assert await flow._lease_host(replaced, [anthropic], {}) == "host-1"

    assert fake.released == ["host-crashed"]
