import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import connect_service
from druks import workflows
from druks.harnesses.exceptions import HarnessSandboxProvisioningError
from druks.sandbox.layout import get_repo_root
from druks.services import Service
from druks.services.exceptions import ServiceNotConnectedError
from druks.testing import seed_run
from druks.workflows import Workflow
from druks.workspaces import RepoWorkspace
from druks_field_notes.models import Repository
from druks_field_notes.workflows import Survey
from pydantic import BaseModel, SecretStr


@pytest.fixture
async def survey(druks_db, monkeypatch):
    """A workflow of a run on a repository, and the fake box of its ``exec``. ``boxes``
    holds what each box started with."""
    await connect_service(
        "github", identity={"app_id": "1", "slug": "druks-operator"}, secrets={"private_key": "pem"}
    )
    box = SimpleNamespace(
        id="host-1",
        ssh_username="exedev",
        exec=AsyncMock(return_value=subprocess.CompletedProcess([], 1, "out", "")),
    )
    boxes = []

    @asynccontextmanager
    async def ephemeral(self, *, idempotency_key=None, **given):
        boxes.append(given)
        yield box

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)

    @asynccontextmanager
    async def lease(self, *, host_id):
        yield

    monkeypatch.setattr("druks.sandbox.client.Client.lease", lease)
    clone = AsyncMock()
    monkeypatch.setattr("druks.workspaces.checkout.ensure", clone)
    run = await seed_run(druks_db, kind=Survey.kind, run_id="wf-9")
    workflow = Workflow()
    workflow.workspace_class = RepoWorkspace
    workflow.subject = await Repository.create(repo="acme/widgets")
    workflow.account_id = run.account_id
    workflow._workflow_id = run.id
    return SimpleNamespace(workflow=workflow, box=box, boxes=boxes, clone=clone)


async def test_exec_runs_the_command_in_a_box_with_the_repo_cloned(survey):
    result = await survey.workflow.exec(
        ["druks-house-rules", "check"], timeout=60, stdin='{"strict": 1}'
    )

    assert result.returncode == 1
    assert result.stdout == "out"
    [given] = survey.boxes
    assert "github" in given["secrets"]
    survey.clone.assert_awaited_once_with(
        survey.box,
        repo_url="https://github.com/acme/widgets",
        ref=None,
        target_path=get_repo_root("exedev"),
        commit=None,
    )
    survey.box.exec.assert_awaited_once_with(
        ["druks-house-rules", "check"],
        cwd=get_repo_root("exedev"),
        timeout=60,
        stdin='{"strict": 1}',
    )


async def test_exec_starts_a_new_box_when_the_first_does_not_start(survey, monkeypatch):
    failures = [HarnessSandboxProvisioningError("exe.dev API request failed with status 502")]

    @asynccontextmanager
    async def ephemeral(self, **given):
        if failures:
            raise failures.pop()
        yield survey.box

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)
    sleep = AsyncMock()
    monkeypatch.setattr(workflows.asyncio, "sleep", sleep)

    assert (await survey.workflow.exec(["true"])).stdout == "out"
    sleep.assert_awaited_once()


async def test_exec_gives_the_box_the_secrets_of_the_call_and_the_facts_of_their_cards(
    survey, declared_services
):
    class Acme(Service):
        host = "api.acme.test"

        class Settings(BaseModel):
            api_key: SecretStr
            account_id: str

    await connect_service("acme", identity={"account_id": "acct-7"}, secrets={"api_key": "key-1"})

    await survey.workflow.exec(["true"], secrets=(Acme.fields.api_key,))

    [given] = survey.boxes
    entry = given["secrets"]["acme_api_key"]
    assert (entry.auth_variable, entry.host) == ("ACME_API_KEY", "api.acme.test")
    # The workspace still gives its own secrets.
    assert "github" in given["secrets"]
    assert given["env"] == {"ACME_ACCOUNT_ID": "acct-7"}
    assert "key-1" not in repr(given)


async def test_exec_starts_no_box_when_the_card_does_not_hold_the_secret(survey, declared_services):
    class Acme(Service):
        host = "api.acme.test"

        class Settings(BaseModel):
            api_key: SecretStr | None = None
            token: SecretStr | None = None

    await connect_service("acme", identity={}, secrets={"token": "token-1"})

    with pytest.raises(ServiceNotConnectedError, match="The card of acme has no 'api_key'"):
        await survey.workflow.exec(["true"], secrets=(Acme.fields.api_key,))

    assert survey.boxes == []


async def test_exec_refuses_a_secret_of_a_service_with_no_host(survey, declared_services):
    class Acme(Service):
        class Settings(BaseModel):
            api_key: SecretStr

    with pytest.raises(TypeError, match="Acme must declare `host`"):
        await survey.workflow.exec(["true"], secrets=(Acme.fields.api_key,))

    assert survey.boxes == []
