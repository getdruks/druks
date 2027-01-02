import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from drukbox_sdk import Secret
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.sandbox.constants import MAX_AGENT_TIMEOUT_SECONDS
from druks.sandbox.models import SecretRef
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.exceptions import MissingSecretError
from druks.secrets.models import VaultSecret
from druks.user_settings.models import InstallationSettings, SettingsOverride

from . import directory, exceptions
from .base import Harness
from .models import ProviderCatalog
from .providers import get_provider, is_registered, provider_label
from .registry import get_harness, get_provider_harness

if TYPE_CHECKING:
    from druks.workflows import Instruction


@dataclass(frozen=True)
class AgentConfig:
    """Shared execution settings with the account's selected credential."""

    harness_class: type[Harness]
    model: str
    subscription: VaultSecret | None
    api_key: VaultSecret | None
    secrets: dict[str, Secret]
    # The secrets a box fetches through the issuer, beyond its pasted key.
    secret_refs: list[SecretRef]
    # The subscription's non-secret facts, for the login a box sees. For the key of a
    # directory provider, the variable that holds it. Empty for any other key.
    identity: dict
    # The variables that a box gets besides its secrets: the settings of a directory
    # provider's key.
    env: dict[str, str]
    billing: str
    effort: str
    timeout: int
    fast_mode: bool
    # Whether the run loads the apps of its subscription: claude.ai connectors or
    # ChatGPT apps.
    include_apps: bool

    @property
    def harness(self) -> str:
        return self.harness_class.name

    @property
    def model_id(self) -> str:
        """The model as the CLI names it, without the provider namespace."""
        return self.model.partition("/")[2]

    @property
    def secrets_hash(self) -> str:
        """A digest of what a box created for this config holds: the pasted key's version
        and its entries without the value, or the subscriptions it fetches."""
        if self.secrets:
            # Harnesses can read one key from different variables, and a box keeps the
            # entries it was created with.
            version = f"{self.api_key.audience_name}.{self.api_key.updated_at:%Y%m%dT%H%M%S}"
            entries = {name: entry.get_service() for name, entry in self.secrets.items()}
            contents = [version, entries]
        else:
            contents = [ref.secret_id for ref in self.secret_refs]
        canonical = json.dumps(contents, sort_keys=True)
        return hashlib.sha256(canonical.encode()).hexdigest()

    @property
    def charged_account_id(self) -> str | None:
        return self.subscription.account_id if self.subscription else None


async def check_config(
    session: AsyncSession, harness_name: str, model: str, billing: str
) -> type[Harness]:
    """The harness that runs the triple; a triple no harness runs raises."""
    harness = get_harness(harness_name)
    if not harness:
        raise exceptions.AgentConfigError(f"no installed harness is named {harness_name!r}.")
    provider_id = model.partition("/")[0]
    if is_registered(provider_id):
        provider = get_provider(provider_id)
        if not harness.has_provider(provider):
            raise exceptions.AgentConfigError(
                f"{harness_name} does not run {provider.label} models."
            )
    else:
        catalog = await ProviderCatalog.lookup(session, provider_id)
        if not catalog:
            raise exceptions.AgentConfigError(
                f"model {model!r} names no provider; add one in Settings → Providers."
            )
        if not harness.has_directory_providers:
            raise exceptions.AgentConfigError(
                f"{harness_name} does not run {catalog.label} models."
            )
        if model not in {entry["id"] for entry in catalog.models}:
            raise exceptions.AgentConfigError(f"{catalog.label} lists no model {model!r}.")
    if billing not in harness.billing_options:
        raise exceptions.AgentConfigError(
            f"{harness_name} runs on an API key only; set billing to api_key."
        )
    return harness


async def check_agent_configs(session: AsyncSession, settings: InstallationSettings) -> None:
    await check_config(
        session, settings.default_harness, settings.default_model, settings.default_billing
    )
    catalog = await Catalog.current(session)
    for agent in (*catalog.instructions.values(), *catalog.bots.values()):
        harness = await SettingsOverride.agent_harness(session, agent.id, settings=settings)
        model = await SettingsOverride.agent_model(session, agent.id, settings=settings)
        billing = await SettingsOverride.agent_billing(session, agent.id, settings=settings)
        try:
            await check_config(session, harness.value, model.value, billing.value)
        except exceptions.AgentConfigError as error:
            raise exceptions.AgentConfigError(f"{agent.id}: {error}") from error


async def check_billing(
    session: AsyncSession, account_id: str | None, model: str, billing: str
) -> None:
    """Refuse a subscription for a bot account. Strangers act under it, and a
    subscription belongs to one person."""
    if (
        billing == "subscription"
        and account_id
        and (await session.get(Account, account_id)).kind == AccountKind.BOT
    ):
        label = await provider_label(session, model.partition("/")[0])
        raise exceptions.AgentConfigError(
            "A public Bot cannot use subscription billing. Select API key billing, "
            f"and add the {label} API key in Settings → Providers."
        )


async def has_credential(
    session: AsyncSession, model: str, billing: str, *, account_id: str | None = None
) -> bool:
    """Whether a live credential runs ``model`` on ``billing``: the installation's key, or
    a subscription of ``account_id``, or of any account when it is not given."""
    audience = Audience.provider(model.partition("/")[0])
    if billing == "api_key":
        return bool(await VaultSecret.lookup(session, SecretKind.STATIC, audience))
    return bool(await VaultSecret.list_subscriptions(session, audience, account_id=account_id))


async def get_agent_execution(
    session: AsyncSession,
    agent_name: str,
    account_id: str | None,
    *,
    settings: InstallationSettings,
    subscription_provider: str | None = None,
) -> tuple[str, str, str]:
    """The harness, model and billing of an instruction's or a Bot's row in the settings.
    ``subscription_provider``, a provider id, runs the row on the subscription of
    ``account_id`` at that provider: on the provider's harness, with the row's model when
    the row runs on that harness, else with the harness's default model on that
    subscription."""
    harness = await SettingsOverride.agent_harness(session, agent_name, settings=settings)
    model = await SettingsOverride.agent_model(session, agent_name, settings=settings)
    billing = await SettingsOverride.agent_billing(session, agent_name, settings=settings)
    if subscription_provider:
        subscription_harness = get_provider_harness(subscription_provider)
        if subscription_harness.name == harness.value:
            return harness.value, model.value, "subscription"
        subscription = await VaultSecret.lookup(
            session,
            SecretKind.SUBSCRIPTION,
            Audience.provider(subscription_provider),
            account_id,
        )
        default_model = await subscription_harness.get_default_model(session, subscription)
        return subscription_harness.name, default_model, "subscription"
    return harness.value, model.value, billing.value


async def get_config(
    session: AsyncSession,
    agent_name: str,
    account_id: str | None,
    *,
    subscription_provider: str | None = None,
    instruction: "Instruction | None" = None,
) -> AgentConfig:
    """Resolve an instruction's or a Bot's shared execution settings and the supplied or
    default account's credential. ``subscription_provider`` runs the row on the account's
    subscription at that provider, as in ``get_agent_execution``. ``instruction`` is the one
    that a run calls: the current release can have another of that name, or none. A missing
    credential raises."""
    agent = instruction
    if not agent:
        catalog = await Catalog.current(session)
        agent = catalog.instructions.get(agent_name) or catalog.bots.get(agent_name)
    if not agent:
        raise KeyError(f"no instruction or bot is registered as {agent_name!r}")
    settings = await InstallationSettings.get_or_create(session)
    harness, model, billing = await get_agent_execution(
        session,
        agent_name,
        account_id,
        settings=settings,
        subscription_provider=subscription_provider,
    )
    effort = await SettingsOverride.agent_effort(session, agent_name, settings=settings)
    timeout = await SettingsOverride.agent_timeout(
        session, agent_name, agent.timeout, settings=settings
    )
    return await build_config(
        session,
        account_id,
        harness_name=harness,
        model=model,
        billing=billing,
        effort=effort.value,
        timeout=timeout.value,
        fast_mode=settings.fast_mode,
        include_apps=settings.include_apps,
    )


async def get_default_config(session: AsyncSession, account_id: str | None) -> AgentConfig:
    """Resolve the installation's execution defaults and the supplied or default account's
    credential. A missing credential raises."""
    settings = await InstallationSettings.get_or_create(session)
    return await build_config(
        session,
        account_id,
        harness_name=settings.default_harness,
        model=settings.default_model,
        billing=settings.default_billing,
        effort=settings.default_effort,
        timeout=settings.default_timeout,
        fast_mode=settings.fast_mode,
        include_apps=settings.include_apps,
    )


async def build_config(
    session: AsyncSession,
    account_id: str | None,
    *,
    harness_name: str,
    model: str,
    billing: str,
    effort: str,
    timeout: int,
    fast_mode: bool,
    include_apps: bool,
) -> AgentConfig:
    """Resolve these execution settings and the supplied or default account's credential.
    A missing credential raises."""
    await check_billing(session, account_id, model, billing)
    account = await Account.get_secrets_owner(session, account_id)
    account_id = account.id if account else None
    harness_class = await check_config(session, harness_name, model, billing)
    provider_id = model.partition("/")[0]
    subscription = None
    provider_key = None
    secrets: dict[str, Secret] = {}
    secret_refs: list[SecretRef] = []
    identity: dict = {}
    env: dict[str, str] = {}
    if billing == "api_key":
        provider_key = await VaultSecret.lookup(
            session, SecretKind.STATIC, Audience.provider(provider_id)
        )
        if not provider_key:
            label = await provider_label(session, provider_id)
            raise exceptions.HarnessNotConnectedError(
                f"add the {label} API key in Settings → Providers."
            )
        if is_registered(provider_id):
            secrets = harness_class.get_secrets(provider_id, provider_key.secrets["value"])
        else:
            secret = directory.get_secret(provider_key)
            secrets = {provider_id: secret}
            identity = {"key_variable": secret.auth_variable}
            env = provider_key.identity["settings"]
    else:
        provider = get_provider(provider_id)
        subscription = await provider.get_subscription(session, account_id)
        try:
            await provider.issue_token(session, subscription.id)
        except MissingSecretError as error:
            raise exceptions.HarnessNotConnectedError(str(error)) from error
        except exceptions.OAuthTokenError as error:
            raise exceptions.HarnessOverloadedError(str(error)) from error
        identity = provider.get_identity(subscription)
        secret_refs = harness_class.get_secret_refs(subscription)
    return AgentConfig(
        harness_class=harness_class,
        model=model,
        subscription=subscription,
        api_key=provider_key,
        secrets=secrets,
        secret_refs=secret_refs,
        identity=identity,
        env=env,
        billing=billing,
        effort=effort,
        # Capped so a single call always fits inside a fresh sandbox lease.
        timeout=min(timeout, MAX_AGENT_TIMEOUT_SECONDS),
        fast_mode=fast_mode,
        include_apps=include_apps,
    )
