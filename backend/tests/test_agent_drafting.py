import inspect
from unittest.mock import AsyncMock

import pytest
from conftest import IDENTITY_HEADER, connect_anthropic_subscription, header_client
from druks.accounts.models import Account
from druks.chat.app import Chat
from druks.chat.contracts import AgentDraftOutput
from druks.chat.workflows import DraftAgent, ImproveInstructions
from druks.durable.enums import FailureKind
from druks.durable.exceptions import FatalError, WorkflowError
from druks.harnesses.constants import LOGIN, SETUP_TOKEN
from druks.harnesses.models import ProviderCatalog
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import SkillCollection
from druks.testing import seed_run

DRAFT = {
    "name": "Security engineer",
    "description": "Reviews pull requests.",
    "instructions": "Read the changes. Name each risk.",
    "skills": ["review"],
    "services": [],
    "harness": "claude",
    "model": "anthropic/claude-opus-4-7",
}


@pytest.fixture
async def draft_run(druks_db, monkeypatch, tmp_path):
    """A member's draft run, with a model that answers what the test gives it."""
    await connect_anthropic_subscription("admin@example.com")
    await connect_anthropic_subscription("member@example.com")
    account = await Account.get_or_create(druks_db, "member@example.com")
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
    model = AsyncMock()
    monkeypatch.setattr(Chat, "draft_agent", model)
    workflow = DraftAgent()
    workflow.account = account
    workflow.account_id = account.id
    return workflow, model


@pytest.mark.parametrize(
    "proposed,form,expected",
    [
        (
            {
                **DRAFT,
                "skills": ["review", "invented", "disabled"],
                "services": ["github", "invented"],
                "model": "anthropic/made-up",
            },
            {"harness": "claude", "model": "anthropic/claude-sonnet-4-6", "is_private": True},
            {
                **DRAFT,
                "services": ["github"],
                "model": "anthropic/claude-sonnet-4-6",
                "is_private": False,
            },
        ),
        (
            DRAFT,
            {"harness": "claude", "model": "anthropic/claude-sonnet-4-6", "is_private": True},
            {**DRAFT, "model": "anthropic/claude-sonnet-4-6", "is_private": False},
        ),
        (
            {**DRAFT, "harness": "pi"},
            {"harness": "claude", "model": "openai/unavailable", "is_private": True},
            {**DRAFT, "is_private": True},
        ),
    ],
    ids=["form-choice", "form-model-over-draft-model", "first-choice"],
)
async def test_draft_keeps_enabled_skills_known_services_and_runnable_choices(
    draft_run, proposed, form, expected
):
    workflow, model = draft_run
    model.return_value = AgentDraftOutput(**proposed, is_private=False)

    draft = await inspect.unwrap(DraftAgent.run)(workflow, prompt="Review code", **form)

    assert draft == expected
    assert [skill["name"] for skill in model.await_args.kwargs["skills"]] == ["review"]
    assert all(choice["model"] != "openai/gpt-5.5" for choice in model.await_args.kwargs["choices"])


async def test_draft_offers_no_model_of_another_type_of_login(draft_run, druks_db):
    workflow, model = draft_run
    plan_only = {"id": "anthropic/claude-plan-only", "label": "Plan only"}
    await ProviderCatalog.create(
        druks_db, "anthropic", [plan_only], label="Anthropic", credential_type=SETUP_TOKEN
    )
    model.return_value = AgentDraftOutput(**DRAFT, is_private=False)

    await inspect.unwrap(DraftAgent.run)(
        workflow, prompt="Review code", harness="claude", model=DRAFT["model"], is_private=True
    )

    offered = {choice["model"] for choice in model.await_args.kwargs["choices"]}
    assert DRAFT["model"] in offered
    assert plan_only["id"] not in offered


async def test_draft_offers_a_plans_models_as_private_and_the_keys_as_public(draft_run, druks_db):
    workflow, model = draft_run
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    await VaultSecret.paste(druks_db, Audience.provider("anthropic"), "sk-ant", pasted_by=admin)
    plan_only = {"id": "anthropic/claude-plan-only", "label": "Plan only"}
    await ProviderCatalog.create(
        druks_db, "anthropic", [plan_only], label="Anthropic", credential_type=LOGIN
    )
    model.return_value = AgentDraftOutput(**DRAFT, is_private=False)

    await inspect.unwrap(DraftAgent.run)(
        workflow, prompt="Review code", harness="claude", model=DRAFT["model"], is_private=True
    )

    offered = {
        (choice["model"], choice["is_private"])
        for choice in model.await_args.kwargs["choices"]
        if choice["harness"] == "claude"
    }
    assert offered == {
        (plan_only["id"], True),
        (DRAFT["model"], False),
        ("anthropic/claude-sonnet-4-6", False),
    }


async def test_a_draft_with_no_model_says_what_to_connect(druks_db):
    workflow = DraftAgent()
    workflow.account = await Account.get_or_create(druks_db, "member@example.com")
    workflow.account_id = workflow.account.id

    with pytest.raises(FatalError, match="Connect a subscription or add a shared API key"):
        await inspect.unwrap(DraftAgent.run)(
            workflow, prompt="Review code", harness="claude", model=DRAFT["model"], is_private=True
        )


async def test_editor_waits_for_the_run(tmp_path, druks_db, monkeypatch):
    account = await Account.get_or_create(druks_db, "member@example.com")
    for workflow, result in (
        (DraftAgent, {**DRAFT, "is_private": False}),
        (ImproveInstructions, "Name each risk."),
    ):
        run = await seed_run(
            druks_db, kind=workflow.kind, account_id=account.id, state="finished", result=result
        )
        monkeypatch.setattr(workflow, "start", AsyncMock(return_value=run.id))
    headers = {IDENTITY_HEADER: account.username}
    form = {"prompt": "Review code", "harness": "claude", "model": "anthropic/claude-sonnet-4-6"}

    with header_client(tmp_path) as client:
        draft = client.post("/api/agents/draft", json={**form, "isPrivate": True}, headers=headers)
        improved = client.post(
            "/api/agents/improve-instructions", json={"instructions": "Be brief."}, headers=headers
        )

    assert draft.json() == {**DRAFT, "isPrivate": False}
    assert improved.json() == {"instructions": "Name each risk."}


@pytest.mark.parametrize(
    ("kind", "failure", "detail"),
    [
        (
            FailureKind.HARNESS,
            "The model returned an empty reply.",
            "Could not improve the instructions: The model returned an empty reply.",
        ),
        (FailureKind.FATAL, "No model can run this agent.", "No model can run this agent."),
    ],
)
async def test_editor_says_why_the_run_failed(
    tmp_path, druks_db, monkeypatch, kind, failure, detail
):
    account = await Account.get_or_create(druks_db, "member@example.com")
    run = await seed_run(
        druks_db,
        kind=ImproveInstructions.kind,
        account_id=account.id,
        state="failed",
        failure=failure,
    )
    run.failure_kind = kind
    await druks_db.flush()
    monkeypatch.setattr(ImproveInstructions, "start", AsyncMock(return_value=run.id))

    with header_client(tmp_path) as client:
        failed = client.post(
            "/api/agents/improve-instructions",
            json={"instructions": "Be brief."},
            headers={IDENTITY_HEADER: account.username},
        )

    assert failed.status_code == 422
    assert failed.json()["detail"] == detail


@pytest.mark.parametrize("state", ["failed", "cancelled"])
async def test_editor_gives_no_reason_for_a_crash_or_a_cancel(
    tmp_path, druks_db, monkeypatch, state
):
    account = await Account.get_or_create(druks_db, "member@example.com")
    run = await seed_run(
        druks_db,
        kind=ImproveInstructions.kind,
        account_id=account.id,
        state=state,
        failure="KeyError: 'secret'",
    )
    monkeypatch.setattr(ImproveInstructions, "start", AsyncMock(return_value=run.id))

    with header_client(tmp_path) as client, pytest.raises(WorkflowError, match=f"is {state}"):
        client.post(
            "/api/agents/improve-instructions",
            json={"instructions": "Be brief."},
            headers={IDENTITY_HEADER: account.username},
        )
