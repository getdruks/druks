from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import settings_client
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.contrib.software_factory.app import SoftwareFactory
from druks.db import db_session
from druks.harnesses.exceptions import HarnessSandboxProvisioningError
from druks.sandbox.exceptions import TemplateNotFound, TemplateUnavailable
from druks.teams.models import Team
from druks.testing import configure_app_for_test, make_settings
from druks.user_settings import routes
from druks.user_settings.models import SettingsOverride
from druks.workflows import Instruction, Workflow
from druks_field_notes.app import FieldNotes
from druks_field_notes.workflows import Summarize
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.engine import Engine


def test_get_settings_leaves_out_the_timezone(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.get("/api/settings")

    assert response.status_code == 200
    body = response.json()
    assert "timezone" not in body
    assert "updatedAt" in body


def test_get_harnesses_lists_the_registry(tmp_path: Path):
    with settings_client(tmp_path) as client:
        harnesses = {
            harness["name"]: harness for harness in client.get("/api/settings/harnesses").json()
        }
    assert list(harnesses) == ["claude", "codex", "opencode", "pi"]
    assert harnesses["claude"] == {
        "name": "claude",
        "provider": "anthropic",
        "billingOptions": ["api_key", "subscription"],
        "hasDirectoryProviders": False,
        "hasChat": True,
    }
    assert harnesses["codex"]["provider"] == "openai"
    assert harnesses["pi"] == {
        "name": "pi",
        "provider": None,
        "billingOptions": ["api_key"],
        "hasDirectoryProviders": False,
        "hasChat": False,
    }


def test_get_settings_carries_the_execution_defaults(tmp_path: Path):
    with settings_client(tmp_path) as client:
        body = client.get("/api/settings").json()
    assert body["defaultHarness"] == "claude"
    assert body["defaultModel"] == "anthropic/claude-opus-4-7"
    assert body["defaultBilling"] == "subscription"
    assert (body["defaultEffort"], body["fastMode"], body["defaultTimeout"]) == (
        "high",
        False,
        1800,
    )
    assert body["includeApps"] is False
    assert "accountId" not in body


MACHINES = {
    "machines": {
        "standard": {"provider": "exe"},
        "big": {"provider": "exe", "cpu": 8, "memory_gb": 16},
    },
    "machine": "standard",
}


@pytest.mark.parametrize(
    ("field", "other"), [("agentMachine", "chatMachine"), ("chatMachine", "agentMachine")]
)
def test_the_operator_picks_the_machine_of_a_box(tmp_path: Path, field, other):
    settings = make_settings(tmp_path, sandbox=MACHINES)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        client.patch("/api/settings", json={field: "big"})
        unknown = client.patch("/api/settings", json={field: "huge"})
        picked = client.get("/api/settings").json()
        cleared = client.patch("/api/settings", json={field: ""}).json()

    assert unknown.status_code == 422
    assert "no machine 'huge'" in unknown.json()["detail"]
    assert (picked[field], picked[f"{field}Managed"], picked[other]) == ("big", False, "")
    assert picked["machines"] == [
        {"value": "standard", "label": "standard (exe, no size)"},
        {"value": "big", "label": "big (exe, 8 cpu, 16 GB)"},
    ]
    assert cleared[field] == ""


@pytest.mark.parametrize(
    ("box", "field", "other"),
    [("agent", "agentMachine", "chatMachine"), ("chat", "chatMachine", "agentMachine")],
)
def test_a_pinned_box_shows_its_machine_as_managed(tmp_path: Path, box, field, other):
    settings = make_settings(tmp_path, sandbox={**MACHINES, "pins": {box: "standard"}})
    with TestClient(configure_app_for_test(settings=settings)) as client:
        refused = client.patch("/api/settings", json={field: "big"})
        body = client.get("/api/settings").json()

    assert refused.status_code == 422
    assert f"sets the {box} box machine to 'standard'" in refused.json()["detail"]
    assert (body[field], body[f"{field}Managed"]) == ("standard", True)
    assert (body[other], body[f"{other}Managed"]) == ("", False)


def test_settings_list_no_machines_when_none_are_declared(tmp_path: Path):
    with settings_client(tmp_path) as client:
        assert client.get("/api/settings").json()["machines"] == []


REMOTE_MACHINES = {**MACHINES, "machines": {**MACHINES["machines"], "remote": {"provider": "e2b"}}}
TOOLCHAIN = "druks.workflows:toolchain"
FIELD_NOTES = "druks_field_notes.workflows:sandboxes/setup.sh"
CHAT = "druks.chat.bridge:sandboxes/chat.sh"


def make_template(status: str, *, provider: str = "exe", last_error: str = "") -> SimpleNamespace:
    return SimpleNamespace(status=status, provider=provider, last_error=last_error)


def test_settings_show_the_template_of_each_box_sandbox_on_its_machines_provider(
    tmp_path: Path, monkeypatch
):
    listed = [make_template("available")]
    list_templates = AsyncMock(return_value=listed)

    async def get_template(*, provider, base_image, setup_script_hash, templates):
        assert templates is listed
        if setup_script_hash == Workflow.sandbox.setup_script_hash:
            return make_template("failed", last_error="apt-get exited 100")
        if setup_script_hash == Summarize.sandbox.setup_script_hash:
            return make_template("available", provider=provider)
        raise TemplateNotFound(setup_script_hash)

    monkeypatch.setattr(
        routes,
        "sandbox_client",
        SimpleNamespace(list_templates=list_templates, get_template=get_template),
    )
    settings = make_settings(tmp_path, sandbox=REMOTE_MACHINES)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        client.patch("/api/settings", json={"chatMachine": "remote"})
        templates = client.get("/api/settings/templates").json()

    by_label = {template.pop("label"): template for template in templates}
    assert by_label[TOOLCHAIN] == {
        "box": "agent",
        "provider": "exe",
        "status": "failed",
        "error": "apt-get exited 100",
    }
    assert by_label[FIELD_NOTES] == {
        "box": "agent",
        "provider": "exe",
        "status": "available",
        "error": "",
    }
    assert by_label[CHAT] == {"box": "chat", "provider": "e2b", "status": "missing", "error": ""}
    # Every row reads the one list that Drukbox gave.
    list_templates.assert_awaited_once_with()
    assert not any("browser" in label for label in by_label)


def test_building_a_template_starts_the_build_without_waiting(tmp_path: Path, monkeypatch):
    create_template = AsyncMock(return_value=make_template("building", provider="e2b"))
    # The build does not wait, so it never reads the template again.
    get_template = AsyncMock(side_effect=AssertionError("the build waited"))
    monkeypatch.setattr(
        "druks.sandbox.templates.sandbox_client",
        SimpleNamespace(create_template=create_template, get_template=get_template),
    )
    settings = make_settings(tmp_path, sandbox=REMOTE_MACHINES)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        client.patch("/api/settings", json={"agentMachine": "remote"})
        built = client.post("/api/settings/templates", json={"label": FIELD_NOTES})
        unknown = client.post("/api/settings/templates", json={"label": "acme:setup.sh"})

    assert built.json() == {
        "box": "agent",
        "label": FIELD_NOTES,
        "provider": "e2b",
        "status": "building",
        "error": "",
    }
    create_template.assert_awaited_once_with(
        setup_script=Summarize.sandbox.read_setup_script().decode(),
        provider="e2b",
        base_image=None,
        label=FIELD_NOTES,
    )
    assert unknown.status_code == 404


def test_templates_answer_503_while_drukbox_does_not_answer(tmp_path: Path, monkeypatch):
    unreachable = AsyncMock(side_effect=HarnessSandboxProvisioningError("connection refused"))
    client_stub = SimpleNamespace(list_templates=unreachable, create_template=unreachable)
    monkeypatch.setattr(routes, "sandbox_client", client_stub)
    monkeypatch.setattr("druks.sandbox.templates.sandbox_client", client_stub)
    settings = make_settings(tmp_path, sandbox=MACHINES)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        read = client.get("/api/settings/templates")
        built = client.post("/api/settings/templates", json={"label": CHAT})

    for response in (read, built):
        assert response.status_code == 503
        assert response.json()["detail"] == "Drukbox did not answer. Try again later."


def test_a_template_that_drukbox_refuses_to_build_answers_why(tmp_path: Path, monkeypatch):
    refusal = TemplateUnavailable("Drukbox refuses to build the sandbox template: no templates")
    monkeypatch.setattr(
        "druks.sandbox.templates.sandbox_client",
        SimpleNamespace(create_template=AsyncMock(side_effect=refusal)),
    )
    settings = make_settings(tmp_path, sandbox=MACHINES)
    with TestClient(configure_app_for_test(settings=settings)) as client:
        built = client.post("/api/settings/templates", json={"label": CHAT})

    assert built.status_code == 409
    assert built.json()["detail"] == str(refusal)


async def test_only_an_admin_reads_the_template_states(tmp_path: Path, druks_db):
    # The first account is the admin. The client then acts as a member.
    await Account.get_or_create(druks_db, "admin@example.com")

    with settings_client(tmp_path) as client:
        refused = client.get("/api/settings/templates")

    assert refused.status_code == 403


def test_patch_settings_judges_the_default_triple_together(tmp_path: Path):
    with settings_client(tmp_path) as client:
        # opencode takes keys only. The harness alone does not fit the subscription default
        # that it inherits.
        alone = client.patch("/api/settings", json={"defaultHarness": "opencode"})
        assert alone.status_code == 422
        assert "API key only" in alone.json()["detail"]
        together = client.patch(
            "/api/settings", json={"defaultHarness": "opencode", "defaultBilling": "api_key"}
        )
        assert together.status_code == 200
        assert (together.json()["defaultHarness"], together.json()["defaultBilling"]) == (
            "opencode",
            "api_key",
        )
        outside = client.patch("/api/settings", json={"defaultModel": "openai/gpt-5.5"})
        assert outside.status_code == 200  # opencode runs any key vendor
        claude = client.patch("/api/settings", json={"defaultHarness": "claude"})
        assert claude.status_code == 422
        assert "does not run OpenAI" in claude.json()["detail"]


def test_a_switched_provider_wakes_the_runs_waiting_out_a_quota(tmp_path: Path, monkeypatch):
    wake = AsyncMock()
    monkeypatch.setattr(Instruction, "wake_runs_waiting_for_quota", wake)
    with settings_client(tmp_path) as client:
        client.patch(
            "/api/settings/apps", json={"instructionEfforts": {"software_factory.implement": "low"}}
        )
        client.patch("/api/settings", json={"defaultEffort": "low"})
        wake.assert_not_awaited()
        client.patch(
            "/api/settings/apps",
            json={
                "instructionHarnesses": {"software_factory.implement": "codex"},
                "instructionModels": {"software_factory.implement": "openai/gpt-5.5"},
            },
        )
        wake.assert_awaited_once()
        client.patch("/api/settings", json={"defaultModel": "anthropic/claude-sonnet-4-5"})
    assert wake.await_count == 2


async def test_accounts_report_the_default_without_a_fallback_setting(druks_db, tmp_path: Path):
    account = await Account.get_or_create(druks_db, "ops@example.com")
    test_operator = await Account.get_or_create(druks_db, "op@example.com")
    await test_operator.set_role(Role.ADMIN)
    with settings_client(tmp_path) as client:
        expected = {
            "id": account.id,
            "username": "ops@example.com",
            "isDefault": True,
            "role": "admin",
        }
        assert expected in client.get("/api/auth/accounts").json()
        assert (
            client.patch("/api/settings", json={"fallbackAccountId": account.id}).status_code == 422
        )


def test_installation_timezone_cannot_be_changed_through_settings(tmp_path: Path):
    with settings_client(tmp_path) as client:
        assert client.patch("/api/settings", json={"timezone": "Europe/Madrid"}).status_code == 422
        response = client.patch("/api/settings/personal", json={"timezone": "Europe/Madrid"})
        assert response.status_code == 200
        assert client.get("/api/settings/personal").json()["timezone"] == "Europe/Madrid"


def test_patch_settings_updates_the_defaults_every_agent_inherits(tmp_path: Path):
    with settings_client(tmp_path) as client:
        patch = client.patch(
            "/api/settings",
            json={
                "defaultHarness": "codex",
                "defaultModel": "openai/gpt-5.5",
                "fastMode": True,
                "includeApps": True,
            },
        )
        assert patch.status_code == 200
        assert patch.json()["defaultModel"] == "openai/gpt-5.5"
        assert patch.json()["includeApps"] is True
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
    assert agents["software_factory.implement"]["harness"] == "codex"
    assert agents["software_factory.implement"]["harnessSource"] == "default"
    assert agents["software_factory.implement"]["model"] == "openai/gpt-5.5"
    assert agents["software_factory.implement"]["source"] == "default"


def test_patch_settings_rejects_defaults_that_break_an_agent_override(tmp_path: Path):
    with settings_client(tmp_path) as client:
        override = client.patch(
            "/api/settings/apps",
            json={
                "instructionModels": {"software_factory.generate_plan": "anthropic/claude-opus-4-7"}
            },
        )
        assert override.status_code == 200

        response = client.patch(
            "/api/settings",
            json={"defaultHarness": "codex", "defaultModel": "openai/gpt-5.5"},
        )

        assert response.status_code == 422
        assert response.json()["detail"] == (
            "software_factory.generate_plan: codex does not run Anthropic models."
        )
        assert client.get("/api/settings").json()["defaultHarness"] == "claude"


def test_patch_settings_rejects_a_model_no_harness_runs(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch("/api/settings", json={"defaultModel": "gpt-5.5"})
    assert response.status_code == 422
    assert "gpt-5.5" in response.json()["detail"]


def test_apps_judge_an_agents_triple_as_it_resolves(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={"instructionHarnesses": {"software_factory.implement": "pi"}},
        )
        assert response.status_code == 422
        assert "API key only" in response.json()["detail"]
        response = client.patch(
            "/api/settings/apps",
            json={"instructionModels": {"software_factory.implement": "openai/gpt-5.5"}},
        )
        assert response.status_code == 422
        assert "does not run OpenAI" in response.json()["detail"]
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.implement"]["harnessSource"] == "default"
        assert agents["software_factory.implement"]["source"] == "default"
        response = client.patch(
            "/api/settings/apps",
            json={
                "instructionHarnesses": {"software_factory.implement": "pi"},
                "instructionBillings": {"software_factory.implement": "api_key"},
            },
        )
        assert response.status_code == 200
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert (
            agents["software_factory.implement"]["harness"],
            agents["software_factory.implement"]["billing"],
        ) == ("pi", "api_key")
        assert agents["software_factory.implement"]["billingSource"] == "override"
        response = client.patch(
            "/api/settings/apps", json={"instructionBillings": {"ghost": "api_key"}}
        )
        assert response.status_code == 422


def _software_factory_app(client: TestClient) -> dict:
    body = client.get("/api/settings/apps").json()
    return next(app for app in body["apps"] if app["name"] == "software_factory")


def _field_notes_settings_fields(client: TestClient) -> dict:
    body = client.get("/api/settings/apps").json()
    field_notes = next(app for app in body["apps"] if app["name"] == "field_notes")
    return {field["name"]: field for field in field_notes["settings"]}


def test_apps_surface_build_agents_and_workflow_defaults(tmp_path: Path):
    with settings_client(tmp_path) as client:
        software_factory = _software_factory_app(client)

    agents = {agent["name"]: agent for agent in software_factory["instructions"]}
    assert agents["software_factory.generate_plan"] == {
        "name": "software_factory.generate_plan",
        "label": "generate_plan",
        "description": "ticket → implementation plan",
        "harness": "claude",
        "harnessSource": "default",
        "model": "anthropic/claude-opus-4-7",
        "source": "default",
        "billing": "subscription",
        "billingSource": "default",
        "effort": "high",
        "effortSource": "default",
        "timeout": 1800,
        "timeoutSource": "default",
    }
    assert agents["software_factory.implement"]["model"] == "anthropic/claude-opus-4-7"
    assert agents["software_factory.triage_human_feedback"]["effortSource"] == "default"
    fields = {field["name"]: field for field in software_factory["workflows"][0]["fields"]}
    assert fields["max_implementation_revisions"]["value"] == 5
    assert fields["plan_gate"] == {
        "name": "plan_gate",
        "label": "Plan gate",
        "help": "Choose who approves the plan before implementation.",
        "choiceDetails": {
            "human": {
                "label": "Human review",
                "help": "You approve every plan. The machine reviewer does not run.",
            },
            "machine": {
                "label": "Machine review",
                "help": (
                    "The machine reviewer checks once. Implementation starts without your approval."
                ),
            },
            "machine_then_human": {
                "label": "Machine then human",
                "help": "The machine reviewer checks once. You then approve the plan.",
            },
            "adaptive": {
                "label": "Adaptive review",
                "help": (
                    "An approved high-confidence plan starts directly. "
                    "All other plans need your approval."
                ),
            },
        },
        "type": "enum",
        "value": "human",
        "default": "human",
        "choices": ["human", "machine", "machine_then_human", "adaptive"],
        "section": "",
        "visibleWhenField": "",
        "visibleWhenValues": [],
        "secretSet": None,
        "multiline": False,
        "overridden": False,
        "managed": False,
    }


async def test_app_secret_round_trip_encrypts_at_rest(tmp_path: Path):
    secret = "signing-pem-value"
    token = "sk-42424242"
    key = "app:field_notes:sync_signing_key"
    with settings_client(tmp_path) as client:
        written = client.patch(
            "/api/settings/apps",
            json={
                "appSettings": {
                    "field_notes": {
                        "visibility": "public",
                        "sync_token": token,
                        "sync_signing_key": secret,
                    }
                }
            },
        )
        stored = (
            await db_session().execute(
                text(
                    "SELECT value, value IS NULL AS value_is_null, secret_value "
                    "FROM settings_overrides WHERE key = :key"
                ),
                {"key": key},
            )
        ).one()
        read = client.get("/api/settings/apps")
        resolved = (await FieldNotes.settings()).sync_signing_key

    assert written.status_code == 200
    assert read.status_code == 200
    assert stored.value_is_null
    assert stored.secret_value
    assert secret.encode() not in stored.secret_value
    assert secret not in written.text
    assert secret not in read.text
    assert token not in written.text
    assert token not in read.text
    assert resolved.get_secret_value() == secret
    field_notes = next(app for app in read.json()["apps"] if app["name"] == "field_notes")
    fields = {field["name"]: field for field in field_notes["settings"]}
    assert fields["sync_signing_key"]["type"] == "secret"
    assert fields["sync_signing_key"]["value"] is None
    assert fields["sync_signing_key"]["default"] is None
    assert fields["sync_signing_key"]["secretSet"]
    assert fields["sync_signing_key"]["overridden"]
    assert fields["sync_token"]["secretSet"]


async def test_app_secret_plaintext_row_is_unset_until_resaved(tmp_path: Path):
    secret = "legacy-plaintext-secret"
    key = "app:field_notes:sync_signing_key"
    db_session().add(SettingsOverride(key=key, value=secret))
    await db_session().flush()

    with settings_client(tmp_path) as client:
        initial_field = _field_notes_settings_fields(client)["sync_signing_key"]
        resolved_initial = (await FieldNotes.settings()).sync_signing_key
        saved = client.patch(
            "/api/settings/apps",
            json={"appSettings": {"field_notes": {"sync_signing_key": secret}}},
        )
        stored = (
            await db_session().execute(
                text(
                    "SELECT value, value IS NULL AS value_is_null, secret_value "
                    "FROM settings_overrides WHERE key = :key"
                ),
                {"key": key},
            )
        ).one()

    assert initial_field["secretSet"] is False
    assert not resolved_initial
    assert saved.status_code == 200
    assert stored.value_is_null
    assert stored.secret_value
    assert secret.encode() not in stored.secret_value


def test_live_choices_load_only_through_the_app_choices_read(tmp_path: Path):
    with settings_client(tmp_path) as client:
        notebook = _field_notes_settings_fields(client)["notebook"]
        choices = client.get("/api/settings/apps/choices?app=field_notes")
        unknown = client.get("/api/settings/apps/choices?app=ghost")

    assert (notebook["type"], notebook["choices"]) == ("str", None)
    assert choices.json() == {
        "notebook": [
            {"value": "", "label": ""},
            {"value": "field", "label": "Field notebook", "group": "Notebooks"},
            {"value": "lab", "label": "Lab notebook", "group": "Notebooks"},
        ]
    }
    assert unknown.status_code == 404


async def test_app_non_secret_setting_stays_in_value(tmp_path: Path):
    status = "Agent Queue"
    key = "app:software_factory:trigger_status"

    with settings_client(tmp_path) as client:
        written = client.patch(
            "/api/settings/apps",
            json={"appSettings": {"software_factory": {"trigger_status": status}}},
        )
        stored = (
            await db_session().execute(
                text("SELECT value, secret_value FROM settings_overrides WHERE key = :key"),
                {"key": key},
            )
        ).one()
        field = next(
            setting
            for setting in _software_factory_app(client)["settings"]
            if setting["name"] == "trigger_status"
        )

    assert written.status_code == 200
    assert stored.value == status
    assert stored.secret_value == b""
    assert (await SoftwareFactory.settings()).trigger_status == status
    assert field["value"] == status
    assert field["overridden"]


def test_incoherent_app_save_is_rejected_and_rolled_back_before_schedules(
    tmp_path: Path, monkeypatch
):
    reconciled = []

    async def record():
        reconciled.append(True)

    monkeypatch.setattr("druks.user_settings.routes.apply_schedules", record)
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={
                "instructionModels": {
                    "software_factory.generate_plan": "anthropic/claude-opus-4-7"
                },
                "appSettings": {"field_notes": {"visibility": "public"}},
            },
        )

        assert response.status_code == 422
        assert response.json()["detail"] == {
            "field_notes": {"sync_token": "Required when visibility is public."}
        }
        assert not reconciled
        assert not _field_notes_settings_fields(client)["visibility"]["overridden"]
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.generate_plan"]["model"] == "anthropic/claude-opus-4-7"


async def test_clearing_a_secret_deletes_its_override_and_stays_coherent(tmp_path: Path):
    key = "app:field_notes:sync_token"

    with settings_client(tmp_path) as client:
        configured = client.patch(
            "/api/settings/apps",
            json={
                "appSettings": {
                    "field_notes": {
                        "visibility": "public",
                        "sync_token": "sk-42",
                        "sync_signing_key": "signing-pem",
                    }
                }
            },
        )
        cleared = client.patch(
            "/api/settings/apps",
            json={
                "appSettings": {
                    "field_notes": {
                        "visibility": "private",
                        "sync_token": None,
                        "sync_signing_key": None,
                    }
                }
            },
        )
        stored = (
            await db_session().execute(
                text("SELECT 1 FROM settings_overrides WHERE key = :key"),
                {"key": key},
            )
        ).one_or_none()
        fields = _field_notes_settings_fields(client)

    assert configured.status_code == 200
    assert cleared.status_code == 200
    assert not stored
    assert not (await FieldNotes.settings()).sync_token
    assert fields["sync_token"]["secretSet"] is False
    assert fields["sync_signing_key"]["secretSet"] is False


async def test_app_secret_the_app_refuses_stays_out_of_the_error(tmp_path: Path):
    # The proof app's validator quotes the token that it refuses.
    await SettingsOverride.set_app_setting(
        db_session(), "field_notes", "sync_token", "not-a-token", is_secret=True
    )

    with settings_client(tmp_path) as client:
        # A cleared field validates nothing until the route's last check of the app.
        cleared = client.patch(
            "/api/settings/apps", json={"appSettings": {"field_notes": {"board_size": None}}}
        )
        with pytest.raises(ValueError) as refused:
            await FieldNotes.settings()

    assert cleared.status_code == 422
    assert "not-a-token" not in cleared.text
    assert "not-a-token" not in str(refused.value)
    assert refused.value.__suppress_context__


def test_apps_override_agent_model_persists(tmp_path: Path):
    with settings_client(tmp_path) as client:
        patch = client.patch(
            "/api/settings/apps",
            json={
                "instructionHarnesses": {"software_factory.implement": "codex"},
                "instructionModels": {"software_factory.implement": "openai/gpt-5.5"},
            },
        )
        assert patch.status_code == 200
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}

    assert agents["software_factory.implement"]["model"] == "openai/gpt-5.5"
    assert agents["software_factory.implement"]["source"] == "override"


def test_apps_accept_a_bot_id_across_the_override_maps(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={
                "instructionHarnesses": {"chat.bot": "codex"},
                "instructionModels": {"chat.bot": "openai/gpt-5.5"},
                "instructionBillings": {"chat.bot": "api_key"},
            },
        )
        assert response.status_code == 200
        apps = client.get("/api/settings/apps").json()["apps"]
        chat = next(app for app in apps if app["name"] == "chat")
        agents = {agent["name"]: agent for agent in chat["instructions"]}

    bot = agents["chat.bot"]
    assert (bot["harness"], bot["model"], bot["billing"]) == ("codex", "openai/gpt-5.5", "api_key")
    assert (bot["harnessSource"], bot["source"], bot["billingSource"]) == (
        "override",
        "override",
        "override",
    )


async def test_apps_reject_a_name_in_neither_registry_without_storing_it(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={
                "instructionHarnesses": {"chat.ghost": "codex"},
                "instructionModels": {"chat.ghost": "openai/gpt-5.5"},
                "instructionBillings": {"chat.ghost": "api_key"},
            },
        )
        stored = (
            await db_session().execute(
                text("SELECT 1 FROM settings_overrides WHERE key LIKE :key"),
                {"key": "agent_%:chat.ghost"},
            )
        ).one_or_none()

    assert response.status_code == 422
    assert "chat.ghost" in response.json()["detail"]
    assert not stored


def test_apps_default_effort_and_per_agent_effort_override(tmp_path: Path):
    with settings_client(tmp_path) as client:
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.generate_plan"]["effort"] == "high"
        assert agents["software_factory.generate_plan"]["effortSource"] == "default"

        client.patch("/api/settings", json={"defaultEffort": "low"})
        client.patch(
            "/api/settings/apps",
            json={"instructionEfforts": {"software_factory.generate_plan": "high"}},
        )
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.generate_plan"]["effort"] == "high"
        assert agents["software_factory.generate_plan"]["effortSource"] == "override"
        assert agents["software_factory.revise_contract"]["effort"] == "low"
        assert agents["software_factory.revise_contract"]["effortSource"] == "default"


def test_apps_reject_unknown_effort(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={"instructionEfforts": {"software_factory.implement": "turbo"}},
        )
    assert response.status_code == 422
    assert "instructionEfforts" in str(response.json()["detail"])


def test_apps_reject_an_unknown_map(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps", json={"agentHarnesses": {"software_factory.implement": "codex"}}
        )
        assert response.status_code == 422
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
    assert agents["software_factory.implement"]["harnessSource"] == "default"


def test_apps_default_timeout_and_per_agent_timeout_override(tmp_path: Path):
    with settings_client(tmp_path) as client:
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.implement"]["timeout"] == 1800
        assert agents["software_factory.implement"]["timeoutSource"] == "default"

        client.patch("/api/settings", json={"defaultTimeout": 1200})
        client.patch(
            "/api/settings/apps", json={"instructionTimeouts": {"software_factory.implement": 3600}}
        )
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.implement"]["timeout"] == 3600
        assert agents["software_factory.implement"]["timeoutSource"] == "override"
        assert agents["software_factory.review_plan"]["timeout"] == 1200
        assert agents["software_factory.review_plan"]["timeoutSource"] == "default"


def test_apps_reject_non_positive_timeout(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={"instructionTimeouts": {"software_factory.implement": 0}},
        )
    assert response.status_code == 422


def test_build_revision_cap_is_a_workflow_setting(tmp_path: Path):
    with settings_client(tmp_path) as client:
        workflow = _software_factory_app(client)["workflows"][0]
        fields = {field["name"]: field for field in workflow["fields"]}
        assert fields["max_implementation_revisions"]["value"] == 5
        assert not fields["max_implementation_revisions"]["overridden"]

        patch = client.patch(
            "/api/settings/apps",
            json={"workflowSettings": {workflow["kind"]: {"max_implementation_revisions": 3}}},
        )
        assert patch.status_code == 200
        fields = {
            field["name"]: field
            for field in _software_factory_app(client)["workflows"][0]["fields"]
        }
        assert fields["max_implementation_revisions"]["value"] == 3
        assert fields["max_implementation_revisions"]["overridden"]


def test_apps_clearing_an_override_reverts_to_the_operator_default(tmp_path: Path):
    with settings_client(tmp_path) as client:
        client.patch(
            "/api/settings/apps",
            json={
                "instructionModels": {"software_factory.generate_plan": "anthropic/claude-opus-4-7"}
            },
        )
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.generate_plan"]["model"] == "anthropic/claude-opus-4-7"
        assert agents["software_factory.generate_plan"]["source"] == "override"

        client.patch(
            "/api/settings/apps",
            json={"instructionModels": {"software_factory.generate_plan": None}},
        )
        agents = {agent["name"]: agent for agent in _software_factory_app(client)["instructions"]}
        assert agents["software_factory.generate_plan"]["model"] == "anthropic/claude-opus-4-7"
        assert agents["software_factory.generate_plan"]["source"] == "default"


def test_apps_reject_unknown_agent_model(tmp_path: Path):
    with settings_client(tmp_path) as client:
        # No installed harness owns this namespace. Nothing can then run it.
        response = client.patch(
            "/api/settings/apps",
            json={"instructionModels": {"software_factory.implement": "llama-3-70b"}},
        )
    assert response.status_code == 422
    assert "llama-3-70b" in response.json()["detail"]


def test_apps_plan_gate_override_persists(tmp_path: Path):
    with settings_client(tmp_path) as client:
        patch = client.patch(
            "/api/settings/apps",
            json={
                "workflowSettings": {"software_factory.build": {"plan_gate": "machine_then_human"}}
            },
        )
        assert patch.status_code == 200
        fields = {
            field["name"]: field
            for field in _software_factory_app(client)["workflows"][0]["fields"]
        }

    assert fields["plan_gate"]["value"] == "machine_then_human"
    assert fields["plan_gate"]["overridden"]


def test_apps_reject_an_unknown_workflow_setting(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={
                "workflowSettings": {
                    "software_factory.build": {"auto_dispatch_on_plan_approval": True}
                }
            },
        )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail == (
        "software_factory.build has no setting 'auto_dispatch_on_plan_approval'. Set a field "
        "that its Settings declares."
    )


def test_apps_reject_out_of_range_workflow_setting(tmp_path: Path):
    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps",
            json={
                "workflowSettings": {"software_factory.build": {"max_implementation_revisions": 99}}
            },
        )
    assert response.status_code == 422


def test_app_settings_read_the_overrides_in_one_query(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    statements: list[str] = []

    def record(connection, cursor, statement, parameters, context, executemany):
        if "settings_overrides" in statement:
            statements.append(statement)

    with settings_client(tmp_path) as client:
        event.listen(Engine, "before_cursor_execute", record)
        try:
            assert client.get("/api/settings/apps").status_code == 200
        finally:
            event.remove(Engine, "before_cursor_execute", record)

    assert len(statements) == 1


async def test_a_member_reads_no_settings_of_an_app_they_cannot_use(tmp_path: Path, druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    await Account.get_or_create(druks_db, "op@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])

    with settings_client(tmp_path) as client:
        settings = client.get("/api/settings/apps").json()["apps"]
        choices = client.get("/api/settings/apps/choices?app=field_notes")

    assert "field_notes" not in {app["name"] for app in settings}
    assert "software_factory" in {app["name"] for app in settings}
    assert choices.status_code == 403
