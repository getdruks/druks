import json

import pytest
from druks.accounts.enums import AccountKind, OffboardingStatus, Role
from druks.accounts.exceptions import InvalidPatError
from druks.accounts.models import Account, PersonalAccessToken
from druks.accounts.services import offboard_account
from druks.browser.models import BrowserProfile, BrowserState
from druks.chat.models import Conversation, Reminder
from druks.durable.engine import get_dbos_client
from druks.mcp.enums import IdentityMode, Toolkit
from druks.mcp.inbound import get_druks_account_token
from druks.mcp.models import McpServer
from druks.notifications.models import Notification
from druks.schedules.constants import RUN_SCHEDULE_WORKFLOW
from druks.schedules.models import Schedule
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.signals import subscribe

SLACK = {"authority": "slack:T1", "subject": "U100"}


@pytest.fixture
async def owner(druks_db) -> Account:
    """The first account, so the default one."""
    return await Account.get_or_create(druks_db, "owner@example.com")


@pytest.fixture
async def alice(druks_db, owner) -> Account:
    return await Account.get_or_create(druks_db, "alice@example.com")


async def sign_in(session, account, audience="service:slack", identity=SLACK) -> VaultSecret:
    return await VaultSecret.connect(
        session,
        audience,
        account_id=account.id,
        refresh_token="refresh",
        scopes=[],
        identity=identity,
    )


async def create_work(session, account) -> tuple[str, str, Schedule]:
    """A personal token, a key that Druks minted for an agent, and a schedule that DBOS
    fires, beside a reminder."""
    _, token = await PersonalAccessToken.create(session, account_id=account.id, name="laptop")
    key = await get_druks_account_token(session, account.id, Toolkit.ALL)
    conversation = await Conversation.create(session, account_id=account.id, body="Review")
    Reminder.create(session, conversation, account, body="Review", delay_seconds=300)
    schedule = await Schedule.create(
        session,
        account=account,
        conversation_id=conversation.id,
        tool="chat_run_task",
        arguments={"task": "Review"},
        cron="0 9 * * *",
        tool_names=["chat_run_task"],
    )
    await session.commit()
    await get_dbos_client().apply_schedules_async(
        [
            {
                "schedule_name": schedule.schedule_name,
                "workflow_name": RUN_SCHEDULE_WORKFLOW,
                "schedule": schedule.cron,
                "context": {"schedule_id": schedule.id},
            }
        ]
    )
    return token, key.secrets["value"].removeprefix("Bearer "), schedule


async def is_accepted(session, token: str) -> bool:
    try:
        await PersonalAccessToken.authenticate(session, token)
    except InvalidPatError:
        return False
    return True


async def is_scheduled(schedule: Schedule) -> bool:
    return bool(await get_dbos_client().get_schedule_async(schedule.schedule_name))


async def test_a_person_keeps_no_way_in_and_others_lose_nothing(druks_db, owner, alice):
    await alice.set_role(Role.ADMIN)
    bob = await Account.get_or_create(druks_db, "bob@example.com")
    token, key, schedule = await create_work(druks_db, alice)
    bob_token, bob_key, bob_schedule = await create_work(druks_db, bob)
    await sign_in(druks_db, alice)
    await sign_in(druks_db, bob, identity={**SLACK, "subject": "U200"})
    subscription = await VaultSecret.store(
        druks_db,
        SecretKind.SUBSCRIPTION,
        Audience.provider("anthropic"),
        secrets={"access_token": "token"},
        account_id=alice.id,
    )
    await alice.update_preferences(chat_subscription="anthropic")
    notice = await Notification.create(
        druks_db,
        account_id=alice.id,
        reason="subscription.login_expiring",
        body="Your login expires.",
        subscription_id=subscription.id,
    )

    assert await offboard_account(druks_db, "Alice@example.com") == OffboardingStatus.OFFBOARDED

    assert not await is_accepted(druks_db, token)
    assert not await is_accepted(druks_db, key)
    assert not await is_scheduled(schedule)
    assert not await Reminder.list_for_account(druks_db, alice.id)
    # A Slack message finds its account by this read.
    assert not await VaultSecret.get_owner_id(druks_db, **SLACK)
    assert not await VaultSecret.list_subscriptions(druks_db, account_id=alice.id)
    assert (alice.role, alice.chat_subscription) == (Role.MEMBER, None)
    await druks_db.refresh(notice)
    assert notice.resolved_at
    assert await Conversation.list_for_account(druks_db, alice)

    assert await is_accepted(druks_db, bob_token)
    assert await is_accepted(druks_db, bob_key)
    assert await is_scheduled(bob_schedule)
    assert await Reminder.list_for_account(druks_db, bob.id)
    assert await VaultSecret.get_owner_id(druks_db, "slack:T1", "U200") == bob.id


async def test_the_default_account_keeps_what_unattended_work_needs(druks_db, owner):
    token, key, schedule = await create_work(druks_db, owner)
    await sign_in(druks_db, owner)

    status = await offboard_account(druks_db, owner.username)

    assert status == OffboardingStatus.DEFAULT_ACCOUNT
    assert not await is_accepted(druks_db, token)
    assert not await is_scheduled(schedule)
    assert not await Reminder.list_for_account(druks_db, owner.id)
    assert await is_accepted(druks_db, key)
    assert await VaultSecret.get_owner_id(druks_db, **SLACK) == owner.id
    assert (owner.role, owner.is_default) == (Role.ADMIN, True)


async def pair_phones(session, **operators: str) -> VaultSecret:
    """A private number of a Bot, with the account that each phone paired with."""
    bot = await Account.create_for_bot(session, AccountKind.BOT)
    return await VaultSecret.store(
        session,
        SecretKind.SESSION,
        Audience.service("waha"),
        secrets={"key": "key"},
        identity={"app": "chat", "session": "one", "operators": operators},
        account_id=bot.id,
    )


async def test_a_private_number_forgets_the_phones_of_the_person_alone(druks_db, owner, alice):
    number = await pair_phones(druks_db, ana=alice.id, ana_work=alice.id, boss=owner.id)

    await offboard_account(druks_db, alice.username)

    await druks_db.refresh(number)
    assert number.identity == {"app": "chat", "session": "one", "operators": {"boss": owner.id}}
    await offboard_account(druks_db, owner.username)
    await druks_db.refresh(number)
    assert number.identity["operators"] == {"boss": owner.id}


async def save_browser_login(session, account: Account | None) -> BrowserProfile:
    profile = await BrowserProfile.create(
        session, account=account, site="atlas.example", is_read_only=True
    )
    cookie = {"name": "session", "value": "v", "domain": "atlas.example", "path": "/"}
    await profile.save_login(json.dumps({"cookies": [cookie], "origins": []}).encode())
    return profile


async def read_cookies(session, profile: BrowserProfile) -> list[dict]:
    return json.loads(await BrowserState.read(session, [profile]))["cookies"]


async def test_only_the_browser_logins_of_the_person_are_deleted(druks_db, owner, alice):
    bob = await Account.get_or_create(druks_db, "bob@example.com")
    profile = await save_browser_login(druks_db, alice)
    kept = [await save_browser_login(druks_db, account) for account in (owner, bob, None)]
    notice = await Notification.create(
        druks_db,
        account_id=alice.id,
        reason="browser.signed_out",
        body="Sign in again.",
        profile_id=profile.id,
    )

    await offboard_account(druks_db, alice.username)
    await offboard_account(druks_db, owner.username)

    await druks_db.refresh(profile)
    await druks_db.refresh(notice)
    assert not profile.is_active
    assert not await read_cookies(druks_db, profile)
    assert notice.resolved_at
    for other in kept:
        await druks_db.refresh(other)
        assert other.is_active
        assert await read_cookies(druks_db, other)


async def test_the_only_admin_stays_admin(druks_db, owner, alice):
    await alice.set_role(Role.ADMIN)
    await owner.set_role(Role.MEMBER)

    assert await offboard_account(druks_db, alice.username) == OffboardingStatus.OFFBOARDED

    assert alice.role == Role.ADMIN


async def test_the_last_personal_grant_of_an_mcp_server_turns_the_server_off(
    druks_db, owner, alice
):
    server = await McpServer.create(druks_db, name="tickets", url="https://tickets.example/mcp")
    server.identity_mode = IdentityMode.PER_USER
    await sign_in(druks_db, alice, Audience.mcp("tickets"), identity={})

    await offboard_account(druks_db, alice.username)

    assert (server.identity_mode, server.is_enabled) == (None, False)


async def test_a_failed_subscriber_leaves_the_tokens_revoked_and_a_repeat_ends_the_sign_in(
    druks_db, owner, alice
):
    _, token = await PersonalAccessToken.create(druks_db, account_id=alice.id, name="laptop")
    await sign_in(druks_db, alice)
    await druks_db.commit()
    failures = [RuntimeError("The app failed.")]

    @subscribe("oauth.disconnected", account_id=alice.id)
    async def fail_once(**_: object) -> None:
        if failures:
            raise failures.pop()

    with pytest.raises(RuntimeError):
        await offboard_account(druks_db, alice.username)
    await druks_db.rollback()

    assert not await is_accepted(druks_db, token)
    assert await VaultSecret.get_owner_id(druks_db, **SLACK) == alice.id
    assert await offboard_account(druks_db, "alice@example.com") == OffboardingStatus.OFFBOARDED
    assert not await VaultSecret.get_owner_id(druks_db, **SLACK)
