from contextlib import suppress

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.enums import AccountKind, OffboardingStatus, Role
from druks.accounts.exceptions import LastAdminError
from druks.accounts.models import Account, PersonalAccessToken
from druks.browser.models import BrowserProfile
from druks.chat.bots.service import unpair_operator
from druks.chat.models import Reminder
from druks.exceptions import ObjectNotFound
from druks.mcp import oauth
from druks.notifications.models import Notification
from druks.schedules.models import Schedule
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret


async def offboard_account(session: AsyncSession, username: str) -> OffboardingStatus:
    """End what lets a person who lost their sign-in still act in Druks: their tokens,
    schedules, reminders, sign-ins, paired phones, browser profiles and admin role. Their
    chats, agents and runs stay.

    Unattended work runs as the default account, so that account keeps its sign-ins, its
    paired phones, its browser profiles, its role and the keys that Druks minted for its
    agents. A repeat ends what is left."""
    account = await Account.get_for_username(session, username)
    if not account or account.kind != AccountKind.OPERATOR:
        raise ObjectNotFound("account", {"username": username})
    secrets = list(
        await session.scalars(
            select(VaultSecret).where(
                VaultSecret.account_id == account.id, VaultSecret.revoked_at.is_(None)
            )
        )
    )
    kept_prefixes = set()
    if account.is_default:
        kept_prefixes = {secret.identity.get("token_prefix") for secret in secrets}
    for token in await PersonalAccessToken.list_for_account(session, account.id):
        if token.token_prefix not in kept_prefixes:
            await token.revoke()
    for schedule in await Schedule.list_for_account(session, account.id):
        await schedule.delete()
    await session.execute(delete(Reminder).where(Reminder.account_id == account.id))
    if account.is_default:
        return OffboardingStatus.DEFAULT_ACCOUNT
    with suppress(LastAdminError):
        await account.set_role(Role.MEMBER)
    await account.update_preferences(chat_subscription=None)
    # The account of a private number's Bot owns the connection that keeps the pairings.
    for connection in await session.scalars(
        select(VaultSecret).where(
            VaultSecret.kind == SecretKind.SESSION,
            VaultSecret.revoked_at.is_(None),
            VaultSecret.identity.has_key("operators"),
        )
    ):
        unpair_operator(connection, account.id)
    for profile in await session.scalars(
        select(BrowserProfile).where(
            BrowserProfile.is_active, BrowserProfile.account_id == account.id
        )
    ):
        await profile.delete()
        await Notification.resolve_notices(session, account=None, profile_id=profile.id)
    # An app's subscriber to oauth.disconnected can fail. The tokens stay revoked then.
    await session.commit()
    for secret in secrets:
        if secret.kind == SecretKind.OAUTH and secret.audience.startswith("mcp:"):
            await oauth.end_connections(session, secret.audience_name, [secret], "user")
        else:
            await secret.revoke("user")
        await Notification.resolve_notices(session, account=None, subscription_id=secret.id)
    return OffboardingStatus.OFFBOARDED
