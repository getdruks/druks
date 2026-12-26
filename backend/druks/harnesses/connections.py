import logging
from contextlib import suppress

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.notifications.models import Notification
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.user_settings.models import InstallationSettings
from druks.workflows import Instruction

from .config import check_agent_configs, has_credential
from .datastructures import CompletedConnect
from .exceptions import AgentConfigError
from .providers import Provider
from .registry import get_provider_harness

logger = logging.getLogger(__name__)


async def connect_subscription(
    session: AsyncSession, provider: Provider, account: Account, completed: CompletedConnect
) -> None:
    """Store the person's subscription from a finished connect flow, refresh the provider's
    model list, and set the shared defaults from it. Commits. A failed refresh rolls the
    session back and leaves the shared defaults."""
    subscription = await VaultSecret.store(
        session,
        SecretKind.SUBSCRIPTION,
        Audience.provider(provider.id),
        account_id=account.id,
        secrets=completed.payload,
        identity={"email": completed.provider_email},
        expires_at=completed.expires_at,
        refresh_token_expires_at=completed.refresh_token_expires_at,
    )
    await Notification.resolve_notices(session, account=account, subscription_id=subscription.id)
    # Commit before provider I/O: flushed rows hold their locks across an await.
    await session.commit()
    # A woken call reads its reset off the latest scrape, which is keyed by the Druks
    # account, so the new subscription's own scrape commits with the wake.
    if provider.has_usage(subscription):
        await provider.poll_usage(session, subscription)
    await Instruction.wake_runs_waiting_for_quota(session)
    await session.commit()
    try:
        # The flow is already spent, so a failed refresh only logs. The rollback expires
        # the rows that the shared defaults read.
        await provider.refresh_catalog(session)
    except Exception:
        logger.exception("Catalog refresh after connect failed")
        with suppress(Exception):
            await session.rollback()
    else:
        await set_shared_defaults(session, account, subscription)


async def connect_token(
    session: AsyncSession, provider: Provider, account: Account, token: str
) -> VaultSecret:
    """Store the person's subscription from a pasted token, and set the shared defaults.
    Commits. Raises :class:`ConnectError` for a token that the provider does not take."""
    credentials, expires_at = provider.parse_token(token)
    subscription = await VaultSecret.store(
        session,
        SecretKind.SUBSCRIPTION,
        Audience.provider(provider.id),
        account_id=account.id,
        secrets=credentials,
        # The token names no email, and Druks fetches no profile with it.
        identity={"email": None},
        expires_at=expires_at,
    )
    await Notification.resolve_notices(session, account=account, subscription_id=subscription.id)
    await Instruction.wake_runs_waiting_for_quota(session)
    await set_shared_defaults(session, account, subscription)
    return subscription


async def connect_key(
    session: AsyncSession, provider: Provider, account: Account, key: str
) -> VaultSecret:
    """Store the installation's key at the provider, with the provider's model list, and
    set the shared defaults. Commits."""
    stored = await VaultSecret.paste(
        session, Audience.provider(provider.id), key, pasted_by=account
    )
    await provider.refresh_catalog(session)
    await set_shared_defaults(session, account, stored)
    return stored


async def set_shared_defaults(
    session: AsyncSession, account: Account, credential: VaultSecret
) -> None:
    """Run the shared defaults on an admin's Anthropic or OpenAI ``credential``, while
    they run on no credential of the installation. Commits."""
    harness = get_provider_harness(credential.audience_name)
    settings = await InstallationSettings.get_or_create(session)
    if (
        account.is_admin
        and harness
        and not await has_credential(session, settings.default_model, settings.default_billing)
    ):
        billing = "subscription" if credential.kind == SecretKind.SUBSCRIPTION else "api_key"
        try:
            async with session.begin_nested():
                await settings.update(
                    default_harness=harness.name,
                    default_model=await harness.get_default_model(session),
                    default_billing=billing,
                )
                await check_agent_configs(session, settings)
        except AgentConfigError as error:
            logger.warning("The shared defaults stay as they are: %s", error)
    await session.commit()
