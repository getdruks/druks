import pytest
from conftest import ConfigOutput, InTestModule
from druks import registry
from druks.accounts.enums import AccountKind, Role
from druks.accounts.models import Account
from druks.apps import App
from druks.chat import Bot, service
from druks.chat.channels.mcp.channel import McpChannel
from druks.chat.channels.mcp.services import Mcp
from druks.chat.enums import BotAccess, ConversationSource
from druks.chat.models import Conversation
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.user_settings.models import InstallationSettings, SettingsOverride
from druks.workflows import Instruction
from sqlalchemy import func, select

CONNECTIONS = "/api/apps/chat/services/mcp/connections"


@pytest.fixture
def sign_in(monkeypatch):
    monkeypatch.setattr(
        get_settings().manager, "authorization_endpoint", "https://sign-in.example.com/authorize"
    )


@pytest.fixture
async def helpdesk(druks_db, monkeypatch, declared_apps, sign_in):
    class Helpdesk(InTestModule, App):
        name = "helpdesk"
        bot = Bot(prompt="helpdesk/bot.md")
        review = Instruction(prompt="review.md", contract=ConfigOutput)
        answer = Instruction(prompt="answer.md", contract=ConfigOutput)

    installed = registry.iter_apps()
    monkeypatch.setattr(registry, "iter_apps", lambda: [*installed, Helpdesk])
    await Account.get_or_create(druks_db, "op@example.com")
    settings = await InstallationSettings.get_or_create(druks_db)
    await settings.update(default_model="anthropic/claude-sonnet-4-6", default_billing="api_key")
    await VaultSecret.store(
        druks_db, SecretKind.STATIC, Audience.provider("anthropic"), secrets={"value": "test-key"}
    )
    return Helpdesk


async def test_the_mcp_channel_needs_only_a_sign_in_service(druks_client, sign_in):
    settings = await druks_client.get("/api/settings/apps")
    services = await druks_client.get("/api/services")

    assert settings.status_code == services.status_code == 200
    assert "mcp" in settings.json()["channels"]
    assert "mcp" not in [service["slug"] for service in services.json()]


async def test_without_a_sign_in_service_mcp_is_hidden_and_refused(
    druks_db, druks_client, helpdesk, monkeypatch
):
    monkeypatch.setattr(get_settings().manager, "authorization_endpoint", "")

    settings = await druks_client.get("/api/settings/apps")
    refused = await druks_client.post(CONNECTIONS, json={"app": helpdesk.name})

    assert "mcp" not in settings.json()["channels"]
    assert refused.status_code == 422
    assert "sign-in service" in refused.json()["detail"]
    assert not await Mcp.get_for_app(druks_db, helpdesk.name)


async def test_turn_on_keeps_one_connection_and_ignores_the_bot_model(
    druks_db, druks_client, helpdesk
):
    await SettingsOverride.set_agent_model(druks_db, helpdesk.bot.id, "openai/gpt-5.4")
    await SettingsOverride.set_agent_billing(druks_db, helpdesk.bot.id, "subscription")

    created = await druks_client.post(CONNECTIONS, json={"app": helpdesk.name})
    again = await druks_client.post(CONNECTIONS, json={"app": helpdesk.name})
    reloaded = await druks_client.get(CONNECTIONS, params={"app": helpdesk.name})

    assert created.status_code == again.status_code == 201
    assert again.json() == created.json()
    assert reloaded.json() == [created.json()]
    connection = await druks_db.get(VaultSecret, created.json()["id"])
    assert connection.kind == SecretKind.SESSION
    assert connection.audience == Audience.service(Mcp.slug)
    assert connection.identity == {"app": helpdesk.name}
    assert not connection.secrets
    assert connection.account.kind == AccountKind.BOT
    bot_count = await druks_db.scalar(
        select(func.count()).select_from(Account).where(Account.kind == AccountKind.BOT)
    )
    assert bot_count == 1


async def test_turn_off_keeps_conversations_and_a_new_connection_gets_a_new_owner(
    druks_db, druks_client, helpdesk
):
    connection = await Mcp.link(druks_db, helpdesk)
    conversation = await Conversation.get_or_create_for_user(
        druks_db,
        connection,
        connection.account_id,
        source=ConversationSource.MCP,
        user_id="external-subject",
        user_name="",
        user_phone="",
        thread_id="",
    )

    removed = await druks_client.delete(f"{CONNECTIONS}/{connection.id}")
    again = await druks_client.delete(f"{CONNECTIONS}/{connection.id}")
    reloaded = await druks_client.get(CONNECTIONS, params={"app": helpdesk.name})

    assert removed.status_code == again.status_code == 204
    assert reloaded.json() == []
    await druks_db.refresh(connection)
    await druks_db.refresh(conversation)
    assert not connection.is_live
    assert connection.revoked_reason == "user"
    assert conversation.connection_id == connection.id
    assert conversation.user_id == "external-subject"
    assert conversation.is_active
    replacement = await Mcp.link(druks_db, helpdesk)
    assert replacement.id != connection.id
    assert replacement.account_id != connection.account_id


@pytest.mark.parametrize(
    ("override", "reason", "instruction"),
    [(True, "subscription billing", "review"), (False, "needs an API key", "answer")],
)
async def test_instruction_billing_and_provider_key_must_allow_mcp(
    druks_db, druks_client, helpdesk, override, reason, instruction
):
    # Druks checks the instructions in the order of their ids and names the first that fails.
    if override:
        await SettingsOverride.set_agent_model(druks_db, helpdesk.review.id, "openai/gpt-5.4")
        await SettingsOverride.set_agent_billing(druks_db, helpdesk.review.id, "subscription")
    else:
        settings = await InstallationSettings.get_or_create(druks_db)
        await settings.update(default_model="openai/gpt-5.4", default_billing="api_key")

    refused = await druks_client.post(CONNECTIONS, json={"app": helpdesk.name})

    assert refused.status_code == 422
    assert f"helpdesk.{instruction}" in refused.json()["detail"]
    assert "OpenAI" in refused.json()["detail"]
    assert reason in refused.json()["detail"]
    assert not await Mcp.get_for_app(druks_db, helpdesk.name)
    assert not await druks_db.scalar(
        select(func.count()).select_from(Account).where(Account.kind == AccountKind.BOT)
    )


@pytest.mark.parametrize("access", [BotAccess.PRIVATE, None])
async def test_only_a_public_bot_can_turn_on_mcp(
    druks_db, druks_client, helpdesk, monkeypatch, access
):
    if access:
        monkeypatch.setattr(helpdesk, "bot", Bot(prompt="helpdesk/bot.md", access=access))
    else:
        monkeypatch.setattr(helpdesk, "bot", None)

    refused = await druks_client.post(CONNECTIONS, json={"app": helpdesk.name})

    assert refused.status_code == 422
    assert "public Bot" in refused.json()["detail"]
    assert not await Mcp.get_for_app(druks_db, helpdesk.name)


async def test_a_member_cannot_turn_mcp_on_or_off(druks_db, druks_client, helpdesk):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    admin.role = Role.ADMIN
    member = await Account.get_or_create(druks_db, "op@example.com")
    member.role = Role.MEMBER
    await druks_db.flush()
    connection = await Mcp.link(druks_db, helpdesk)

    refused_on = await druks_client.post(CONNECTIONS, json={"app": helpdesk.name})
    refused_off = await druks_client.delete(f"{CONNECTIONS}/{connection.id}")

    assert refused_on.status_code == refused_off.status_code == 403
    await druks_db.refresh(connection)
    assert connection.is_live


async def test_mcp_conversations_keep_outcomes_without_an_agent_turn(druks_db, helpdesk):
    connection = await Mcp.link(druks_db, helpdesk)
    conversation = await Conversation.get_or_create_for_user(
        druks_db,
        connection,
        connection.account_id,
        source=ConversationSource.MCP,
        user_id="external-subject",
        user_name="",
        user_phone="",
        thread_id="",
    )

    delivery = await service.report_outcome(druks_db, conversation.id, "The work is done.")

    assert conversation.channel is McpChannel
    assert conversation.channel.service is Mcp
    assert not delivery
    [message] = await conversation.list_pending_messages(druks_db)
    assert message.body == "The work is done."
