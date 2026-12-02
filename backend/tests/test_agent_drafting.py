import asyncio
import json
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import (
    IDENTITY_HEADER,
    connect_anthropic_subscription,
    header_client,
    installation_key,
)
from drukbox_sdk.exceptions import SandboxCapacityError
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.constants import REPLY_TIMEOUT_SECONDS
from druks.chat.exceptions import ChatBridgeError
from druks.chat.models import Conversation
from druks.durable.models import Run
from druks.harnesses.exceptions import HarnessSandboxProvisioningError
from druks.harnesses.models import ProviderCatalog
from druks.mcp.models import McpServer
from druks.sandbox.models import SandboxIdentity
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import SkillCollection
from druks.user_settings.models import SettingsOverride
from sqlalchemy import func, select

DRAFT = {
    "name": "Security engineer",
    "description": "Reviews pull requests.",
    "instructions": "Read the changes. Name each risk.",
    "skills": ["review"],
    "harness": "claude",
    "model": "anthropic/claude-opus-4-7",
    "isPrivate": False,
}

REQUEST = {
    "description": "Review code",
    "harness": "claude",
    "model": "anthropic/claude-sonnet-4-6",
    "isPrivate": True,
}


@pytest.fixture
async def chat_reply(druks_db, monkeypatch, tmp_path):
    await connect_anthropic_subscription("admin@example.com")
    subscription = await connect_anthropic_subscription("member@example.com")
    account = await Account.get_or_create(druks_db, "member@example.com")
    await SettingsOverride.set_agent_harness(druks_db, "chat.bot", "claude")
    await SettingsOverride.set_agent_model(druks_db, "chat.bot", "anthropic/claude-sonnet-4-6")
    await SettingsOverride.set_agent_billing(druks_db, "chat.bot", "subscription")
    await ProviderCatalog.create(
        druks_db,
        "anthropic",
        [
            {"id": DRAFT["model"], "label": "Opus"},
            {"id": "anthropic/claude-sonnet-4-6", "label": "Sonnet"},
        ],
        label="Anthropic",
    )
    await ProviderCatalog.create(
        druks_db, "openai", [{"id": "openai/gpt-5.5", "label": "GPT"}], label="OpenAI"
    )
    collection = await SkillCollection.create(
        druks_db,
        source="https://example.com/skills",
        name="Team skills",
        skills=[
            InstalledSkill(
                name=name,
                description=f"{name} description",
                path=str(tmp_path / name),
                content_hash=name,
            )
            for name in ("review", "disabled")
        ],
    )
    collection.skills[1].enabled = False
    await druks_db.flush()
    host = SimpleNamespace(
        exec=AsyncMock(return_value=CompletedProcess([], 0, json.dumps(DRAFT), "")),
        aclose=AsyncMock(),
    )
    sandbox = AsyncMock(return_value=(host, None))
    monkeypatch.setattr(service, "get_sandbox", sandbox)
    return account, subscription, host, sandbox


@pytest.mark.parametrize("billing", ["subscription", "api_key"])
async def test_draft_uses_chat_billing_and_catalog_without_saving(
    tmp_path: Path, druks_db, chat_reply, billing
):
    account, subscription, host, sandbox = chat_reply
    key = await installation_key()
    await SettingsOverride.set_agent_billing(druks_db, "chat.bot", billing)
    headers = {IDENTITY_HEADER: account.username}

    with header_client(tmp_path) as client:
        response = client.post("/api/agents/draft", json=REQUEST, headers=headers)
        assert response.status_code == 200
        assert response.json() == DRAFT
        for model in (Agent, Conversation, Run):
            assert await druks_db.scalar(select(func.count()).select_from(model)) == 0
    config = sandbox.await_args.kwargs["config"]
    assert sandbox.await_args.args[1] == account.id
    assert sandbox.await_args.kwargs["scoped_to"] == "chat"
    assert config.billing == billing
    if billing == "subscription":
        assert config.subscription.id == subscription.id
        assert config.charged_account_id == account.id
    else:
        assert config.api_key.id == key.id
    assert host.exec.await_args.kwargs["timeout"] == REPLY_TIMEOUT_SECONDS
    command = host.exec.await_args.args[0]
    assert command[:4] == ["claude", "-p", "--model", "claude-sonnet-4-6"]
    assert '"name": "review"' in command[-1]
    assert '"name": "disabled"' not in command[-1]
    assert "openai/gpt-5.5" not in command[-1]
    assert '"isPrivate": true' in command[-1]
    assert '"isPrivate": false' in command[-1]
    host.aclose.assert_awaited_once()


async def test_improve_uses_chat_connections_without_saving(tmp_path, druks_db, chat_reply):
    account, _, host, sandbox = chat_reply
    await McpServer.create(
        druks_db,
        name="linear",
        url="https://mcp.linear.app/mcp",
        secret_headers={"Authorization": "Bearer lin_secret"},
    )
    sign_in = await VaultSecret.connect(
        druks_db,
        Audience.service("github"),
        account_id=account.id,
        refresh_token="ghr_one",
        scopes=[],
        identity={"authority": "https://github.com", "subject": "1", "login": "octocat"},
    )
    instructions = "\nKeep this heading.\nBe brief.\n"
    improved = "Keep this heading.\nName each risk.\n<script>alert(1)</script>"
    host.exec.return_value = CompletedProcess([], 0, improved, "")
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/agents/improve-instructions",
            json={"instructions": instructions},
            headers={IDENTITY_HEADER: account.username},
        )
    assert response.status_code == 200
    assert response.json() == {"instructions": improved}
    assert json.dumps(instructions) in host.exec.await_args.args[0][-1]
    refs = sandbox.await_args.kwargs["secret_refs"]
    assert [ref.name for ref in refs] == ["mcp_linear_header_0", "github"]
    assert refs[-1].secret_id == sign_in.id
    host.aclose.assert_awaited_once()
    for model in (Agent, Conversation, Run):
        assert await druks_db.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize(
    "output",
    [
        "not JSON",
        json.dumps({**DRAFT, "name": "  "}),
        json.dumps({**DRAFT, "isPrivate": "false"}),
        json.dumps({**DRAFT, "ownerId": "someone-else"}),
    ],
)
async def test_invalid_model_output_is_refused(tmp_path, druks_db, chat_reply, output):
    account, _, host, _ = chat_reply
    host.exec.return_value = CompletedProcess([], 0, output, "")
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/agents/draft",
            json=REQUEST,
            headers={IDENTITY_HEADER: account.username},
        )
    assert response.status_code == 422
    assert await druks_db.scalar(select(func.count()).select_from(Agent)) == 0
    host.aclose.assert_awaited_once()


@pytest.mark.parametrize(
    "route,body",
    [
        ("draft", REQUEST),
        ("improve-instructions", {"instructions": "Review code"}),
    ],
)
async def test_missing_chat_billing_refuses_before_the_model(
    tmp_path, druks_db, chat_reply, route, body
):
    account, subscription, host, sandbox = chat_reply
    await subscription.revoke("user")
    with header_client(tmp_path) as client:
        response = client.post(
            f"/api/agents/{route}", json=body, headers={IDENTITY_HEADER: account.username}
        )
    assert response.status_code == 422
    assert "Your Chat configuration cannot run" in response.json()["detail"]
    sandbox.assert_not_awaited()
    host.exec.assert_not_awaited()


@pytest.mark.parametrize(
    "failure,reason",
    [
        ("timeout", "The Chat box did not answer. Try again."),
        ("overloaded", "claude could not answer: API Error: 529 overloaded. Try again."),
        ("auth", "claude could not answer: Invalid API key"),
        ("empty", "claude could not answer: The model returned an empty reply. Try again."),
        ("ssh", "The Chat box could not start. Try again."),
    ],
)
async def test_reply_failure_closes_the_box_and_leaves_no_draft(
    tmp_path, druks_db, chat_reply, failure, reason
):
    account, _, host, _ = chat_reply
    if failure == "timeout":
        host.exec.side_effect = TimeoutError
    elif failure == "ssh":
        host.exec.side_effect = OSError("connection closed")
    else:
        host.exec.return_value = CompletedProcess(
            [],
            0 if failure == "empty" else 1,
            {"overloaded": "API Error: 529 overloaded", "auth": "Invalid API key", "empty": ""}[
                failure
            ],
            "",
        )
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/agents/improve-instructions",
            json={"instructions": "Review code"},
            headers={IDENTITY_HEADER: account.username},
        )
    assert response.status_code == 422
    assert response.json()["detail"] == f"Could not improve the instructions: {reason}"
    host.aclose.assert_awaited_once()
    assert await druks_db.scalar(select(func.count()).select_from(Agent)) == 0


@pytest.mark.parametrize(
    "prefix,suffix",
    [
        ("```json\n", "\n```"),
        ("Here is the draft:\n", ""),
        ("", "\nReview this draft before you save."),
        ('Treat {this as an aside}. {"note": "draft follows"}\n', ""),
    ],
    ids=["fence", "sentence-before", "sentence-after", "brace-in-opening"],
)
async def test_draft_accepts_wrapped_json_and_keeps_only_runnable_choices(
    tmp_path, chat_reply, prefix, suffix
):
    account, _, host, _ = chat_reply
    proposed = {**DRAFT, "skills": ["review", "invented", "disabled"], "model": "anthropic/made-up"}
    host.exec.return_value = CompletedProcess([], 0, prefix + json.dumps(proposed) + suffix, "")
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/agents/draft", json=REQUEST, headers={IDENTITY_HEADER: account.username}
        )
    assert response.status_code == 200
    assert response.json() == {**DRAFT, "model": REQUEST["model"], "isPrivate": True}


async def test_unavailable_form_default_falls_back_to_a_runnable_choice(tmp_path, chat_reply):
    account, _, host, _ = chat_reply
    host.exec.return_value = CompletedProcess([], 0, json.dumps({**DRAFT, "harness": "pi"}), "")
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/agents/draft",
            json={**REQUEST, "model": "openai/unavailable"},
            headers={IDENTITY_HEADER: account.username},
        )
    assert response.status_code == 200
    assert response.json() == {**DRAFT, "isPrivate": True}


@pytest.mark.parametrize(
    "failure,reason",
    [
        (
            HarnessSandboxProvisioningError("unavailable"),
            "The Chat box could not start. Try again.",
        ),
        (TimeoutError(), "The Chat box start check timed out. Try again."),
    ],
)
async def test_chat_box_failure_is_clear(tmp_path, chat_reply, failure, reason):
    account, _, host, sandbox = chat_reply
    sandbox.side_effect = failure
    with header_client(tmp_path) as client:
        response = client.post(
            "/api/agents/improve-instructions",
            json={"instructions": "Review code"},
            headers={IDENTITY_HEADER: account.username},
        )
    assert response.status_code == 422
    assert response.json()["detail"] == f"Could not improve the instructions: {reason}"
    host.exec.assert_not_awaited()


async def test_reply_deadline_cancels_provisioning_and_revokes_its_identity(
    druks_db, chat_reply, monkeypatch
):
    account, _, host, sandbox = chat_reply
    identity, _ = await SandboxIdentity.create(
        druks_db,
        account_id=account.id,
        run_id=None,
        scoped_to="chat",
        secret_refs=[],
        secrets_hash="",
    )
    provider = SimpleNamespace(
        create_host=AsyncMock(side_effect=SandboxCapacityError("at host limit", retry_after=60)),
        aclose=AsyncMock(),
    )

    async def get_box(*args, **kwargs):
        host = await service.sandbox_client.provision(
            identity=identity, delete_on_cancel=kwargs["delete_on_cancel"]
        )
        return host, identity

    sandbox.side_effect = get_box
    monkeypatch.setattr(service.sandbox_client, "_api", lambda: provider)
    monkeypatch.setattr(service, "REPLY_TIMEOUT_SECONDS", 1)

    with pytest.raises(ChatBridgeError, match="within three minutes"):
        await asyncio.wait_for(service.get_reply(druks_db, account.id, "Draft an agent"), timeout=5)

    provider.create_host.assert_awaited_once()
    provider.aclose.assert_awaited_once()
    await druks_db.refresh(identity)
    assert identity.revoked_at
    host.exec.assert_not_awaited()
