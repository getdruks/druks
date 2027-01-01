import logging
from contextlib import suppress

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.notifications.models import Notification
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.user_settings.models import InstallationSettings
from druks.workflows import Instruction

from . import directory
from .config import check_agent_configs, has_credential
from .datastructures import CompletedConnect
from .exceptions import AgentConfigError, ProviderEntryError
from .models import ProviderCatalog
from .opencode import OpenCodeHarness
from .providers import Provider
from .registry import get_provider_harness

logger = logging.getLogger(__name__)


async def connect_subscription(
    session: AsyncSession, provider: Provider, account: Account, completed: CompletedConnect
) -> None:
    """Store the person's subscription from a finished connect flow, refresh the model list
    of their plan, and set the shared defaults from it. Commits. A failed refresh rolls the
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
    await Instruction.wake_runs_waiting_for_provider(session)
    await session.commit()
    try:
        # The flow is already spent, so a failed refresh only logs. The rollback expires
        # the rows that the shared defaults read.
        await provider.refresh_catalog(session, subscription)
    except Exception:
        logger.exception("Catalog refresh after connect failed")
        with suppress(Exception):
            await session.rollback()
    else:
        await set_shared_defaults(session, account, subscription)


async def connect_token(
    session: AsyncSession, provider: Provider, account: Account, token: str
) -> VaultSecret:
    """Store the person's subscription from a pasted token, refresh the model list of their
    plan, and set the shared defaults. Commits. Raises :class:`ConnectError` for a token
    that the provider does not take."""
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
    await Instruction.wake_runs_waiting_for_provider(session)
    # Commit before provider I/O: flushed rows hold their locks across an await.
    await session.commit()
    await provider.refresh_catalog(session, subscription)
    await set_shared_defaults(session, account, subscription)
    return subscription


async def connect_key(
    session: AsyncSession, provider: Provider, account: Account, key: str
) -> VaultSecret:
    """Store the installation's key at the provider, with the shared model list read over
    it, and set the shared defaults. Commits."""
    stored = await VaultSecret.paste(
        session, Audience.provider(provider.id), key, pasted_by=account
    )
    await Instruction.wake_runs_waiting_for_provider(session)
    await provider.refresh_catalog(session, stored)
    await set_shared_defaults(session, account, stored)
    return stored


async def set_shared_defaults(
    session: AsyncSession, account: Account, credential: VaultSecret
) -> None:
    """Run the shared defaults on an admin's Anthropic or OpenAI ``credential``, while
    they run on no credential of the installation. Commits."""
    harness = get_provider_harness(credential.audience_name)
    if account.is_admin and harness:
        billing = "subscription" if credential.kind == SecretKind.SUBSCRIPTION else "api_key"
        model = await harness.get_default_model(session, credential)
        await fill_shared_defaults(session, harness.name, model, billing)
    await session.commit()


async def fill_shared_defaults(
    session: AsyncSession, harness: str, model: str, billing: str
) -> None:
    """Run the shared defaults on this model, while they run on no credential of the
    installation."""
    settings = await InstallationSettings.get_or_create(session)
    if not await has_credential(session, settings.default_model, settings.default_billing):
        try:
            async with session.begin_nested():
                await settings.update(
                    default_harness=harness, default_model=model, default_billing=billing
                )
                await check_agent_configs(session, settings)
        except AgentConfigError as error:
            logger.warning("The shared defaults stay as they are: %s", error)


async def sync_configuration(session: AsyncSession) -> None:
    """Install the providers that druks.toml configures, and remove the ones that it no
    longer does. A start with the same files changes nothing. Raises
    :class:`ProviderEntryError` for a provider that druks.toml cannot configure."""
    entries = get_settings().providers.configured
    configurable_ids = {
        provider["provider"] for provider in directory.list_providers() if not provider["settings"]
    }
    if refused_ids := entries.keys() - configurable_ids:
        raise ProviderEntryError(
            f"druks.toml cannot configure these providers: {', '.join(sorted(refused_ids))}. "
            "Remove their [providers.<id>] tables and secret files, and connect them in "
            "Settings → Providers."
        )
    keys = {key.audience_name: key for key in await VaultSecret.list_keys(session)}
    for provider_id, key in keys.items():
        if key.is_managed and provider_id not in entries:
            await key.revoke("entry_removed")
            catalog = await ProviderCatalog.lookup(session, provider_id)
            await catalog.delete()
    for provider_id, entry in entries.items():
        secrets = {"value": entry.api_key.get_secret_value()}
        key = keys.get(provider_id)
        is_installed = key and key.is_managed and key.secrets == secrets
        if not is_installed:
            await VaultSecret.store(
                session,
                SecretKind.STATIC,
                Audience.provider(provider_id),
                secrets=secrets,
                identity={"settings": {}, "managed": True},
            )
        model_id = f"{provider_id}/{entry.model}"
        await directory.add_configured_model(session, provider_id, model_id)
        await fill_shared_defaults(session, OpenCodeHarness.name, model_id, "api_key")
