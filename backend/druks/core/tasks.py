import logging
from zoneinfo import ZoneInfo

from druks.browser.models import BrowserRecording
from druks.catalog import Catalog
from druks.catalog.models import Release
from druks.chat.models import Conversation
from druks.db import db_session
from druks.durable import engine
from druks.durable.constants import STALE_PARKED_FAILURE
from druks.durable.models import Run
from druks.files.storage import reap_deleted_file_bytes
from druks.harnesses.constants import LOGIN_EXPIRING_MESSAGE, LOGIN_WARNING_MARGIN
from druks.harnesses.credit import ModelCredit
from druks.harnesses.datastructures import RotationResult
from druks.harnesses.directory import refresh_added_catalogs
from druks.harnesses.providers import get_provider, get_providers
from druks.models import Base
from druks.notifications.datastructures import LoginNoticeReason
from druks.notifications.models import Notification
from druks.notifications.outbox import notify_account
from druks.registry import service_registry
from druks.sandbox import gate
from druks.sandbox.client import sandbox_client
from druks.sandbox.models import SandboxIdentity
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceStoppedError
from druks.services.health import clear_stop, mark_stopped
from druks.usage.models import UsageScrape
from druks.webhooks.models import WebhookDelivery
from druks.workflows import Instruction, task

logger = logging.getLogger(__name__)


# Scheduled here because @task registration is app-scoped and core is the
# platform's app; the files concern owns the mechanics.
@task(every="0 * * * *")
async def reap_deleted_files() -> None:
    await reap_deleted_file_bytes(db_session())


@task(every="0 * * * *")
async def release_idle_sessions() -> None:
    await Conversation.release_idle_sessions(db_session())


@task(every="0 * * * *")
async def reap_browser_recordings() -> None:
    await BrowserRecording.reap(db_session())


@task(every="0 * * * *")
async def reap_usage_readings() -> None:
    await UsageScrape.prune_older_than(db_session(), days=30)


# Once a day, because each start, save and install makes at most one release.
@task(every="30 3 * * *")
async def reap_releases() -> None:
    catalog = await Catalog.current(db_session())
    # The worker runs this release until its next start, and it can be older than the current one.
    held = await Run.list_held_releases(db_session(), catalog) | {catalog.release_id}
    await Release.reap(db_session(), held=held)


@task(every="45 3 * * *")
async def reap_webhook_deliveries() -> None:
    # Meta can send a delivery again for up to seven days.
    await WebhookDelivery.prune_older_than(db_session(), days=30)


@task(every="*/15 * * * *")
async def refresh_tokens() -> None:
    # Fifteen minutes keeps every token inside its refresh margin and does
    # almost nothing on most ticks.
    subscriptions = await VaultSecret.list_subscriptions(db_session())

    # A rotation ends the token every box holds, so a due one waits for an
    # idle subscription unless it is urgent. Plain values: each refresh
    # commits and expires the session's rows.
    rows = [
        (
            subscription.audience_name,
            subscription.id,
            get_provider(subscription.audience_name).needs_refresh(subscription),
            get_provider(subscription.audience_name).refresh_is_urgent(subscription),
        )
        for subscription in subscriptions
    ]

    for provider_id, subscription_id, is_due, is_urgent in rows:
        provider = get_provider(provider_id)
        if is_due:
            async with gate.shut(subscription_id) as is_idle:
                if is_idle or is_urgent:
                    result = await provider.rotate_token(db_session(), subscription_id)
                else:
                    result = RotationResult(provider_id, "busy", subscription_id=subscription_id)
        else:
            result = await provider.rotate_token(db_session(), subscription_id)
        _log_result(result)


@task(every="*/5 * * * *")
async def refresh_usage() -> None:
    for subscription in await VaultSecret.list_subscriptions(db_session()):
        provider = get_provider(subscription.audience_name)
        if provider.has_usage(subscription) and await UsageScrape.is_due(
            db_session(), subscription, now=Base.utc_now()
        ):
            await provider.poll_usage(db_session(), subscription)


@task(every="*/5 * * * *")
async def recheck_credit() -> None:
    """Ask the provider of each model that runs wait for whether the API key has credit
    again. One small request answers for all of them, and it starts no sandbox."""
    has_ended_hold = False
    for model in await Run.list_models_without_credit(db_session()):
        audience = Audience.provider(model.partition("/")[0])
        api_key = await VaultSecret.lookup(db_session(), SecretKind.STATIC, audience)
        if api_key and await ModelCredit(api_key, model).recheck():
            has_ended_hold = True
    if has_ended_hold:
        await Instruction.wake_runs_waiting_for_provider(db_session())


@task(every="0 * * * *")
async def warn_before_logins_expire() -> None:
    now = Base.utc_now()
    for subscription in await VaultSecret.list_subscriptions(db_session()):
        expires_at = subscription.refresh_token_expires_at
        # No warning once the login has expired: nothing can save it by then.
        if expires_at and now < expires_at <= now + LOGIN_WARNING_MARGIN:
            # A new sign-in resolves the warning, so an open one is about this end of the login.
            warning = Notification.select_open_notices(subscription.account).where(
                Notification.subscription_id == subscription.id
            )
            if not await db_session().scalar(warning):
                provider = get_provider(subscription.audience_name)
                await notify_account(
                    db_session(),
                    subscription.account_id,
                    reason=LoginNoticeReason.LOGIN_EXPIRING,
                    subscription_id=subscription.id,
                    body=LOGIN_EXPIRING_MESSAGE.format(
                        provider=provider.label,
                        expires_at=expires_at.astimezone(ZoneInfo(subscription.account.timezone)),
                    ),
                    path="/settings/providers",
                )


@task(every="0 * * * *")
async def release_orphan_boxes() -> None:
    # A run that died without its cleanup leaves its box until the lease ends.
    for identity in await SandboxIdentity.list_orphans(db_session()):
        logger.info("releasing the orphan box %s of run %s", identity.host_id, identity.run_id)
        await sandbox_client.release(host_id=identity.host_id)


@task(every="0 * * * *")
async def cancel_stale_parked_runs() -> None:
    # A stale run holds its subject's slot, and no reply can answer it.
    for run in await Run.list_stale_parked(db_session()):
        logger.info(
            "cancelling run %s: its ask on gate %s expired at %s",
            run.id,
            run.input_gate,
            run.input_expires_at,
        )
        await run.cancel(failure=STALE_PARKED_FAILURE)


@task(every="*/5 * * * *")
async def record_step_changes() -> None:
    for run in await Run.list_step_changed(db_session()):
        await run.record_step_change()


@task
async def apply_schedules() -> None:
    """Apply a change of a schedule setting now, not at the next start of the worker. web
    enqueues this in the transaction that saves the setting."""
    await engine.apply_schedules(db_session())


@task(every="17 3 * * *")
async def check_service_access() -> None:
    """Ask each provider whether the service's card still works. An agent's calls go from
    its sandbox, so Druks does not see a provider refuse them."""
    for service in service_registry.all():
        slug = service.slug
        row = await VaultSecret.lookup(db_session(), service.secret_kind, Audience.service(slug))
        if not row:
            continue
        try:
            await service.check_access(row)
        except ServiceStoppedError as error:
            await mark_stopped(slug, str(error), row.get_fingerprint())
        except Exception as error:  # noqa: BLE001 — a failed check of one service must not stop the others
            # A provider that gives no answer, or another answer, says nothing about the key.
            logger.warning("Could not check %s: %s", slug, type(error).__name__)
        else:
            await clear_stop(slug)
        # The wait for the next provider must not hold the lock on this card.
        await db_session().commit()


@task(every="0 6 * * *")
async def refresh_catalogs() -> None:
    for provider in get_providers():
        await provider.refresh_catalog(db_session())
        # The fetch of the next provider must not hold the locks on these lists.
        await db_session().commit()
    await refresh_added_catalogs(db_session())


def _log_result(result: RotationResult) -> None:
    if result.action == "busy":
        logger.info(
            "deferring %s rotation for subscription %s; calls active",
            result.provider,
            result.subscription_id,
        )
    elif result.action == "refreshed":
        logger.info(
            "refreshed %s token for subscription %s; expires_at=%s",
            result.provider,
            result.subscription_id,
            result.expires_at,
        )
    elif result.action == "failed" and result.error != "no_credentials":
        # invalid_grant => that subscription must reconnect; network/http_* => transient.
        # no_credentials is a row deleted mid-tick, not a failure — stay quiet.
        logger.warning(
            "token refresh failed for %s subscription %s: %s",
            result.provider,
            result.subscription_id,
            result.error,
        )
