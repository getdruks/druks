from unittest.mock import AsyncMock

import pytest
from conftest import (
    CONFIG_PROBE,
    IDENTITY_HEADER,
    connect_anthropic_subscription,
    header_client,
    settings_client,
)
from druks.accounts.exceptions import AuthConfigurationError
from druks.accounts.models import Account
from druks.db import db_session
from druks.harnesses.config import get_config
from druks.harnesses.exceptions import HarnessNotConnectedError
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.slack import Slack
from druks.services.slack.client import SlackClient
from druks.testing import make_settings
from druks.user_settings.models import InstallationSettings, SettingsOverride
from druks.workflows import _run_instance
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize
from sqlalchemy.exc import IntegrityError


async def test_account_creation_copies_defaults_once(tmp_path, druks_db, monkeypatch):
    monkeypatch.setattr(
        "druks.accounts.models.get_settings",
        lambda: make_settings(tmp_path, timezone="Europe/Madrid"),
    )
    alice = await Account.get_or_create(druks_db, "alice@example.com")
    assert alice.timezone == "Europe/Madrid"
    assert alice.theme == "system"
    await alice.update_preferences(timezone="America/New_York")
    existing = await Account.get_or_create(druks_db, "alice@example.com")
    assert existing.id == alice.id
    assert existing.timezone == "America/New_York"
    with header_client(tmp_path) as client:
        assert client.get(
            "/api/settings/personal", headers={IDENTITY_HEADER: alice.username}
        ).json() == {
            "timezone": "America/New_York",
            "theme": "system",
            "notificationChannelId": None,
            "chatSubscription": None,
            "dockApps": None,
        }


ANA = "U100"


class _SlackChannels(SlackClient):
    """The bot is a member of #ops, #alerts, and the private #payroll and #layoffs. Ana's
    Slack user is in #payroll too."""

    async def users_conversations(self, **params):
        payroll = {"id": "C4", "name": "payroll", "is_private": True}

        async def pages():
            if params["user"] == ANA:
                yield {"channels": [payroll]}
            else:
                yield {"channels": [{"id": "C3", "name": "ops", "is_private": False}]}
                yield {
                    "channels": [
                        {"id": "C1", "name": "alerts", "is_private": False},
                        payroll,
                        {"id": "C5", "name": "layoffs", "is_private": True},
                    ]
                }

        return pages()


@pytest.fixture
def slack_channels(monkeypatch):
    async def get_client():
        return _SlackChannels()

    monkeypatch.setattr(Slack, "get_client", get_client)


async def test_a_person_chooses_a_channel_the_bot_is_in(tmp_path, druks_db, slack_channels):
    with settings_client(tmp_path) as client:
        saved = client.patch("/api/settings/personal", json={"notificationChannelId": "C1"})
        assert saved.status_code == 200
        assert saved.json()["notificationChannelId"] == "C1"
        outside = client.patch("/api/settings/personal", json={"notificationChannelId": "C2"})
        assert outside.status_code == 422
        assert "Choose a channel from the list" in outside.json()["detail"]
        assert client.get("/api/settings/personal").json()["notificationChannelId"] == "C1"
        direct = client.patch("/api/settings/personal", json={"notificationChannelId": None})
        assert direct.status_code == 200
        assert direct.json()["notificationChannelId"] is None


async def test_a_person_chooses_a_subscription_that_they_connected_or_follows_the_team(
    tmp_path, druks_db
):
    await connect_anthropic_subscription("op@example.com")
    with settings_client(tmp_path) as client:
        new = client.get("/api/settings/personal").json()["chatSubscription"]
        saved = client.patch(
            "/api/settings/personal", json={"chatSubscription": "anthropic"}
        ).json()
        unconnected = client.patch("/api/settings/personal", json={"chatSubscription": "openai"})
        unknown = client.patch("/api/settings/personal", json={"chatSubscription": "gemini"})
        absent = client.patch("/api/settings/personal", json={"theme": "dark"}).json()
        cleared = client.patch("/api/settings/personal", json={"chatSubscription": None}).json()

    assert new is None
    assert saved["chatSubscription"] == "anthropic"
    assert unconnected.status_code == 422
    assert unconnected.json()["detail"] == (
        "Connect your OpenAI subscription in Settings → Providers first."
    )
    assert unknown.status_code == 422
    # Neither a refused value nor a change of another field changes the choice.
    assert absent["chatSubscription"] == "anthropic"
    assert cleared["chatSubscription"] is None


async def test_a_person_without_slack_sees_the_public_channels_by_name(tmp_path, slack_channels):
    with settings_client(tmp_path) as client:
        listed = client.get("/api/notifications/channels")
    assert listed.json() == [{"id": "C1", "name": "alerts"}, {"id": "C3", "name": "ops"}]


async def test_a_person_sees_and_chooses_only_the_private_channels_that_they_are_in(
    tmp_path, druks_db, slack_channels
):
    account = await Account.get_or_create(druks_db, "op@example.com")
    await VaultSecret.connect(
        druks_db,
        Audience.service(Slack.slug),
        account_id=account.id,
        refresh_token="xoxe-1",
        scopes=None,
        identity={"subject": ANA},
    )
    await druks_db.commit()
    with settings_client(tmp_path) as client:
        listed = client.get("/api/notifications/channels")
        shared = client.patch("/api/settings/personal", json={"notificationChannelId": "C4"})
        hidden = client.patch("/api/settings/personal", json={"notificationChannelId": "C5"})
    assert [channel["name"] for channel in listed.json()] == ["alerts", "ops", "payroll"]
    assert shared.status_code == 200
    assert hidden.status_code == 422


async def test_the_database_refuses_duplicate_installation_settings(druks_db):
    await InstallationSettings.get_or_create(druks_db)
    with pytest.raises(IntegrityError):
        async with druks_db.begin_nested():
            druks_db.add(InstallationSettings(id=2))
            await druks_db.flush()


async def test_the_database_refuses_a_second_default_account(druks_db):
    first = await Account.get_or_create(druks_db, "alice@example.com")
    assert first.is_default
    with pytest.raises(IntegrityError):
        async with druks_db.begin_nested():
            druks_db.add(Account(username="bob@example.com", is_default=True))
            await druks_db.flush()


async def test_run_account_is_the_explicit_account_or_default(druks_db):
    default = await Account.get_or_create(druks_db, "alice@example.com")
    explicit = await Account.get_or_create(druks_db, "bob@example.com")

    assert (await Account.get_for_run(druks_db, account_id=None)).id == default.id
    assert (await Account.get_for_run(druks_db, account_id=explicit.id)).id == explicit.id


async def test_before_setup_execution_refuses_to_create_a_run(druks_db):
    note = await Note.create(body="before setup")
    with pytest.raises(AuthConfigurationError, match="Complete account setup"):
        await _run_instance(Summarize, subject=note.identity, input_={})


async def test_unattended_subscription_requires_a_connection(druks_db):
    assert not await Account.get_default(druks_db)
    with pytest.raises(
        HarnessNotConnectedError, match="connect your Anthropic subscription"
    ) as error:
        await get_config(druks_db, agent_name=CONFIG_PROBE.id, account_id=None)
    assert error.value.code == "not_connected"


async def test_unattended_api_key_uses_installation_config_without_a_default_account(druks_db):
    account = Account(username="alice@example.com")
    session = db_session()
    session.add(account)
    await session.flush()
    await VaultSecret.paste(
        druks_db,
        audience=Audience.provider("anthropic"),
        value="test-api-key",
        pasted_by=account,
    )
    installation = await InstallationSettings.get_or_create(druks_db)
    await installation.update(default_billing="api_key", default_effort="low")
    assert not await Account.get_default(druks_db)

    config = await get_config(druks_db, agent_name=CONFIG_PROBE.id, account_id=None)

    assert config.api_key.secrets["value"] == "test-api-key"
    assert not config.subscription
    assert config.effort == "low"


async def test_accounts_share_execution_defaults_and_keep_their_own_subscriptions(druks_db):
    alice = await connect_anthropic_subscription("alice@example.com")
    bob = await connect_anthropic_subscription("bob@example.com")
    installation = await InstallationSettings.get_or_create(druks_db)
    await installation.update(default_effort="low", default_timeout=600, fast_mode=True)

    for account_id, subscription in (
        (None, alice),
        (alice.account_id, alice),
        (bob.account_id, bob),
    ):
        config = await get_config(druks_db, agent_name=CONFIG_PROBE.id, account_id=account_id)
        assert config.subscription.id == subscription.id
        assert (config.effort, config.timeout, config.fast_mode) == ("low", 600, True)
    await SettingsOverride.set_agent_effort(druks_db, name=CONFIG_PROBE.id, value="high")
    for account_id in (None, alice.account_id, bob.account_id):
        config = await get_config(druks_db, agent_name=CONFIG_PROBE.id, account_id=account_id)
        assert config.effort == "high"


async def test_personal_api_is_scoped_and_does_not_retime_schedules(
    tmp_path, druks_db, monkeypatch
):
    apply_schedules = AsyncMock()
    monkeypatch.setattr("druks.user_settings.routes.apply_schedules", apply_schedules)
    with header_client(tmp_path) as client:
        alice = {IDENTITY_HEADER: "alice@example.com"}
        bob = {IDENTITY_HEADER: "bob@example.com"}
        inherited = client.get("/api/settings/personal", headers=alice).json()
        assert set(inherited) == {
            "timezone",
            "theme",
            "notificationChannelId",
            "chatSubscription",
            "dockApps",
        }
        assert inherited["theme"] == "system"
        saved_theme = client.patch("/api/settings/personal", headers=alice, json={"theme": "dark"})
        assert saved_theme.status_code == 200
        assert saved_theme.json()["theme"] == "dark"
        assert client.get("/api/settings/personal", headers=bob).json()["theme"] == "system"
        assert (await Account.get_for_username(druks_db, "alice@example.com")).theme == "dark"
        saved = client.patch(
            "/api/settings/personal", headers=alice, json={"timezone": "America/New_York"}
        )
        assert saved.status_code == 200
        account = await Account.get_for_username(druks_db, "alice@example.com")
        assert account.timezone == "America/New_York"
        assert client.get("/api/settings/personal", headers=bob).json()["timezone"] == "UTC"
        assert "timezone" not in client.get("/api/settings", headers=alice).json()
        apply_schedules.assert_not_awaited()
        assert (
            client.patch(
                "/api/settings/personal", headers=alice, json={"accountId": "someone-else"}
            ).status_code
            == 422
        )


async def test_accounts_keep_their_own_dock_order(tmp_path, druks_db):
    alice = {IDENTITY_HEADER: "alice@example.com"}
    bob = {IDENTITY_HEADER: "bob@example.com"}
    path = "/api/settings/personal"
    names = ["software_factory", "uninstalled", "field_notes"]

    with header_client(tmp_path) as client:
        saved = client.patch(path, headers=alice, json={"dockApps": names})
        assert saved.json()["dockApps"] == names
        assert client.get(path, headers=bob).json()["dockApps"] is None
        client.patch(path, headers=bob, json={"dockApps": []})
        client.patch(path, headers=alice, json={"theme": "dark"})
        assert client.get(path, headers=alice).json()["dockApps"] == names
        assert client.get(path, headers=bob).json()["dockApps"] == []


async def test_null_leaves_the_saved_dock_unchanged(tmp_path, druks_db):
    path = "/api/settings/personal"
    with settings_client(tmp_path) as client:
        client.patch(path, json={"dockApps": ["field_notes"]})
        response = client.patch(path, json={"dockApps": None})
        assert response.json()["dockApps"] == ["field_notes"]


@pytest.mark.parametrize(
    ("names", "error"),
    [
        ("field_notes", "list_type"),
        (["field_notes", 1], "string_type"),
        (["field_notes", "field_notes"], "value_error"),
    ],
)
async def test_the_dock_requires_a_list_of_unique_names(tmp_path, druks_db, names, error):
    with settings_client(tmp_path) as client:
        response = client.patch("/api/settings/personal", json={"dockApps": names})
        assert response.status_code == 422
        assert response.json()["detail"][0]["type"] == error


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("defaultHarness", "codex"),
        ("defaultModel", "openai/gpt-5.5"),
        ("defaultBilling", "api_key"),
        ("defaultEffort", "low"),
        ("fastMode", True),
        ("defaultTimeout", 600),
        ("timezone", "not-a-timezone"),
        ("theme", "sepia"),
    ],
)
async def test_invalid_edit_keeps_account_preferences(tmp_path, druks_db, field, value):
    with settings_client(tmp_path) as client:
        response = client.patch("/api/settings/personal", json={field: value})
        assert response.status_code == 422
        assert client.patch("/api/settings/personal", json={}).status_code == 200
    assert (await Account.get_default(druks_db)).timezone == "UTC"
    assert (await Account.get_default(druks_db)).theme == "system"


async def test_a_shared_agent_override_goes_to_the_installation_settings(tmp_path, druks_db):
    await Account.get_or_create(druks_db, "op@example.com")

    with settings_client(tmp_path) as client:
        response = client.patch(
            "/api/settings/apps", json={"instructionHarnesses": {CONFIG_PROBE.id: "claude"}}
        )

    assert response.status_code == 200
    assert await SettingsOverride.read(druks_db, f"agent_harness:{CONFIG_PROBE.id}") == "claude"
