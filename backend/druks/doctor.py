import asyncio
import importlib
import inspect
import os
import pkgutil
import shlex
import socket
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from urllib.parse import urlparse

import httpx
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from dbos._dbos import _get_or_create_dbos_registry
from drukbox_sdk import SandboxAPI, Secret
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .accounts.models import Account
from .apps.loader import load_installed_apps
from .browser.sessions import BrowserSession
from .chat.bridge import Bridge
from .chat.channels.base import Channel
from .database import (
    create_async_engine_from_url,
    create_engine_from_url,
    list_migration_histories,
    session_scope,
)
from .harnesses.providers import get_providers
from .harnesses.registry import get_harnesses
from .mcp.constants import BEARER_HEADER, BEARER_PREFIX
from .mcp.inbound import get_druks_mcp_server
from .registry import (
    _ROLES,
    autodiscover,
    iter_apps,
    iter_instructions,
    iter_workflows,
    service_registry,
    webhook_registry,
)
from .sandbox.client import sandbox_client
from .sandbox.exceptions import TemplateNotFound
from .sandbox.templates import get_declared_sandboxes, get_template_id
from .secrets.datastructures import Audience
from .secrets.enums import SecretKind
from .secrets.models import VaultSecret
from .services import Service, ServiceNotConnectedError
from .services.github import Github
from .services.github.exceptions import GitHubAppHasNoWebhookError
from .settings import Settings, configure_settings, load_settings
from .skills.models import Skill
from .user_settings.reads import list_live_choices
from .webhooks.base import Webhook
from .workflows import Workflow, _Task

_MCP_PROBE_VARIABLE = "DRUKS_DOCTOR_KEY"


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    # The operator clears it in the dashboard, so it prints but never drives
    # the exit code.
    pending: bool = False


@asynccontextmanager
async def _check_engine(settings: Settings):
    # The suite patches this to hand in the fixture's connection.
    engine = create_async_engine_from_url(settings.database_url.get_secret_value())
    try:
        yield engine
    finally:
        await engine.dispose()


async def check_service_identities(settings: Settings) -> list[CheckResult]:
    """One result per declared service. An identity is a database row, like a
    harness connection."""
    for app in iter_apps():
        app.discover()

    try:
        async with _check_engine(settings) as engine, session_scope(engine):
            results: list[CheckResult] = []
            for service in service_registry.all():
                name = f"{service.slug}_identity"
                if await service.is_connected():
                    row = await service.get()
                    facts = " ".join(f"{key}={value}" for key, value in row.identity.items())
                    results.append(CheckResult(name=name, ok=True, detail=f"connected; {facts}"))
                else:
                    results.append(
                        CheckResult(
                            name=name,
                            ok=not service.required,
                            pending=service.required,
                            detail=f"not connected — connect {service.title} in "
                            "Settings → Connections → Services.",
                        )
                    )
            return results
    except Exception as error:  # noqa: BLE001 — a DB-read failure is a fail, not a crash
        return [
            CheckResult(
                name="service_identities", ok=False, detail=f"cannot read the identities: {error}"
            )
        ]


async def check_installations(settings: Settings) -> CheckResult:
    """The operator App's installation accounts: where druks may act. The
    client factory reads the identity row, so a session is bound for the call."""
    try:
        async with _check_engine(settings) as engine:
            async with session_scope(engine):
                client = await Github.get_app_client()
            accounts = await client.list_installation_accounts()
    except ServiceNotConnectedError:
        return CheckResult(
            name="installations",
            ok=False,
            pending=True,
            detail="github is not connected — connect it in Settings → Connections → Services.",
        )
    except Exception as error:  # noqa: BLE001 — doctor reports, never raises
        return CheckResult(
            name="installations",
            ok=False,
            detail=f"could not list operator App installations: {error}",
        )
    if not accounts:
        return CheckResult(
            name="installations",
            ok=False,
            pending=True,
            detail="operator App has no installations — install it on your org/user",
        )
    return CheckResult(
        name="installations",
        ok=True,
        detail=f"operator App installed on: {', '.join(accounts)}",
    )


async def check_app_permissions(settings: Settings) -> CheckResult:
    """The permissions the manifest asks for that the operator App lacks. GitHub
    reads a manifest once, at creation, so an App outlives the set it was made with."""
    if Github.is_managed():
        return CheckResult(name="app_permissions", ok=True, detail="managed")
    try:
        async with _check_engine(settings) as engine:
            async with session_scope(engine):
                client = await Github.get_app_client()
            granted = (await client.get_app())["permissions"]
    except ServiceNotConnectedError:
        return CheckResult(
            name="app_permissions",
            ok=False,
            pending=True,
            detail="github is not connected — connect it in Settings → Connections → Services.",
        )
    except Exception as error:  # noqa: BLE001 — doctor reports, never raises
        return CheckResult(
            name="app_permissions",
            ok=False,
            detail=f"could not read the operator App's permissions: {error}",
        )
    access = ("", "read", "write", "admin")
    missing = [
        f"{name}: {asked}"
        for name, asked in Github.manifest["default_permissions"].items()
        if access.index(granted.get(name, "")) < access.index(asked)
    ]
    if missing:
        return CheckResult(
            name="app_permissions",
            ok=False,
            pending=True,
            detail=f"operator App lacks {', '.join(missing)} — raise them on GitHub under "
            "Developer settings → GitHub Apps → Permissions & events, then accept the "
            "change on each installed account.",
        )
    return CheckResult(name="app_permissions", ok=True, detail="operator App has every permission")


async def check_app_webhook(settings: Settings) -> CheckResult:
    """Whether GitHub's deliveries to the operator App's webhook reach Druks. Druks
    stores no record of a delivery that it refused, so the check reads the newest one
    on GitHub. It also names the manifest's events that the App does not subscribe to."""
    if Github.is_managed():
        return CheckResult(name="app_webhook", ok=True, detail="managed")
    url = f"{settings.urls.webhook_base}/_external/github/events/"
    try:
        async with _check_engine(settings) as engine:
            async with session_scope(engine):
                client = await Github.get_app_client()
                row = await Github.get()
            delivery = await client.get_newest_webhook_delivery()
            subscribed = (await client.get_app())["events"]
    except ServiceNotConnectedError:
        return CheckResult(
            name="app_webhook",
            ok=False,
            pending=True,
            detail="github is not connected — connect it in Settings → Connections → Services.",
        )
    except GitHubAppHasNoWebhookError:
        # GitHub refuses a webhook that the internet cannot reach, so only an install with
        # an HTTPS address needs one, the rule of Github.get_manifest.
        if not settings.urls.webhook_base.startswith("https://"):
            return CheckResult(name="app_webhook", ok=True, detail="operator App has no webhook")
        return CheckResult(
            name="app_webhook",
            ok=False,
            pending=True,
            detail=f"operator App has no webhook — set its webhook URL to {url} and make it "
            "active on GitHub under Developer settings → GitHub Apps → General",
        )
    except Exception as error:  # noqa: BLE001 — doctor reports, never raises
        return CheckResult(
            name="app_webhook",
            ok=False,
            detail=f"could not read the operator App's webhook: {error}",
        )
    problems = []
    if delivery and not 200 <= delivery["status_code"] < 300:
        failed = f"GitHub's delivery at {delivery['delivered_at']} got a {delivery['status_code']}"
        # The card in Settings refuses a change while druks.toml configures it.
        card = "druks.toml" if Github.is_configured() else "Settings → Connections → Services"
        if delivery["status_code"] != 401:
            problems.append(
                f"{failed} — check that the App's webhook URL is {url} and read "
                "`docker compose logs web`, then redeliver it"
            )
        elif row.secrets.get("webhook_secret"):
            problems.append(
                f"{failed}: set the same webhook secret on GitHub and in {card}, then redeliver it"
            )
        else:
            problems.append(
                f"{failed}: Druks has no webhook secret — paste the App's webhook secret in "
                f"{card}, then redeliver it"
            )
    missing = [event for event in Github.manifest["default_events"] if event not in subscribed]
    if missing:
        problems.append(
            f"operator App does not subscribe to {', '.join(missing)} — tick them on GitHub "
            "under Developer settings → GitHub Apps → Permissions & events"
        )
    if problems:
        return CheckResult(name="app_webhook", ok=False, pending=True, detail="; ".join(problems))
    status = f"answered {delivery['status_code']}" if delivery else "none yet"
    return CheckResult(
        name="app_webhook",
        ok=True,
        detail=f"operator App subscribes to every event; newest delivery {status}",
    )


def _credentials_check(
    provider_id: str,
    *,
    connected: bool,
    expires_at: datetime | None,
    key_set_by: str | None = None,
) -> CheckResult:
    """``connected`` is the default account's subscription; ``key_set_by``
    names who pasted the provider's API key, when one exists."""
    check_name = f"{provider_id}_credentials"
    key_note = f"API key set by {key_set_by}" if key_set_by else ""
    if not connected:
        if key_note:
            return CheckResult(check_name, ok=True, detail=f"no subscription; {key_note}")
        return CheckResult(
            check_name,
            ok=False,
            pending=True,
            detail=f"not connected — connect {provider_id} in Settings.",
        )
    if expires_at and expires_at <= datetime.now(UTC):
        return CheckResult(
            check_name,
            ok=False,
            detail=f"token expired {expires_at.isoformat()} — reconnect {provider_id}.",
        )
    detail = f"connected; token expires {expires_at.isoformat()}" if expires_at else "connected"
    if key_note:
        detail = f"{detail}; {key_note}"
    return CheckResult(check_name, ok=True, detail=detail)


def check_provider_credentials(settings: Settings) -> list[CheckResult]:
    # One result per registered provider. Doctor is a one-off, so a plain
    # session reads the rows and never binds the ambient registry.
    engine = create_engine_from_url(settings.database_url.get_secret_value())
    try:
        with Session(engine) as session:
            default_account_id = session.scalar(select(Account.id).where(Account.is_default))
            results: list[CheckResult] = []
            for provider in get_providers():
                row = session.scalar(
                    select(VaultSecret).where(
                        VaultSecret.kind == SecretKind.SUBSCRIPTION,
                        VaultSecret.audience == Audience.provider(provider.id),
                        VaultSecret.account_id == default_account_id,
                        VaultSecret.revoked_at.is_(None),
                    )
                )
                key = session.scalar(
                    select(VaultSecret).where(
                        VaultSecret.kind == SecretKind.STATIC,
                        VaultSecret.audience == Audience.provider(provider.id),
                        VaultSecret.revoked_at.is_(None),
                    )
                )
                if key:
                    key_set_by = session.scalar(
                        select(Account.username).where(Account.id == key.identity["pasted_by"])
                    )
                else:
                    key_set_by = None
                results.append(
                    _credentials_check(
                        provider.id,
                        connected=bool(row),
                        expires_at=row.expires_at if row else None,
                        key_set_by=key_set_by,
                    )
                )
            return results
    except Exception as error:  # noqa: BLE001 — a DB-read failure is one fail, not a doctor crash
        return [
            CheckResult(
                name="provider_credentials",
                ok=False,
                detail=f"cannot read credentials: {error}",
            )
        ]
    finally:
        engine.dispose()


def check_webhook_ingress(settings: Settings) -> CheckResult:
    """An unsigned probe must come back 401 from druks itself. Anything else
    died in front of it."""
    host = settings.urls.webhook_host
    if not host:
        return CheckResult(name="webhook_ingress", ok=True, detail="not configured")
    url = f"https://{host}/_external/github/events/"
    try:
        response = httpx.post(url, content=b"{}", timeout=10.0)
    except Exception as error:  # noqa: BLE001 — DNS/connect/TLS failures surface as fail
        return CheckResult(name="webhook_ingress", ok=False, detail=f"POST {url}: {error}")
    if response.status_code == 401:
        return CheckResult(name="webhook_ingress", ok=True, detail=f"{url} reaches druks")
    server = response.headers.get("server", "?")
    return CheckResult(
        name="webhook_ingress",
        ok=False,
        detail=f"POST {url} got HTTP {response.status_code} from server={server} — not reaching druks.",  # noqa: E501
    )


def check_data_dir(settings: Settings) -> CheckResult:
    data_dir = settings.data_dir
    if not data_dir.exists():
        return CheckResult(name="data_dir", ok=False, detail=f"{data_dir} does not exist.")
    probe = data_dir / ".doctor-write-probe"
    try:
        probe.write_text("ok")
        probe.unlink()
    except OSError as error:
        return CheckResult(name="data_dir", ok=False, detail=f"{data_dir} not writable: {error}")
    return CheckResult(name="data_dir", ok=True, detail=str(data_dir))


def check_database(settings: Settings) -> CheckResult:
    try:
        engine = create_engine_from_url(settings.database_url.get_secret_value())
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        engine.dispose()
    except Exception as error:  # noqa: BLE001 — any DB error surfaces as a fail
        return CheckResult(
            name="database",
            ok=False,
            detail=f"connecting to Postgres failed (is it up + migrated?): {error}",
        )
    return CheckResult(name="database", ok=True, detail="reachable")


async def check_migrations(settings: Settings) -> list[CheckResult]:
    """One result per migration history that ``druks init-db`` upgrades."""
    try:
        histories = list_migration_histories(settings.database_url.get_secret_value())
        async with _check_engine(settings) as engine, session_scope(engine) as session:
            revisions = await (await session.connection()).run_sync(
                lambda sync_connection: {
                    version_table: MigrationContext.configure(
                        sync_connection, opts={"version_table": version_table}
                    ).get_current_heads()
                    for _, version_table, _ in histories
                }
            )
        results = []
        for app_name, version_table, config in histories:
            name = f"{app_name}:migrations" if app_name else "migrations"
            scripts = ScriptDirectory.from_config(config)
            heads = scripts.get_heads()
            current_revisions = revisions[version_table]
            unknown_revisions = set(current_revisions) - {
                script.revision for script in scripts.walk_revisions()
            }
            if not heads and not current_revisions:
                result = CheckResult(
                    name, ok=True, detail=f"no revisions in {version_table} yet; nothing to run"
                )
            elif not current_revisions:
                result = CheckResult(
                    name,
                    ok=False,
                    detail=f"no revision in {version_table}; the migrations never ran — "
                    "run `druks init-db`.",
                )
            elif set(current_revisions) == set(heads):
                result = CheckResult(name, ok=True, detail=f"at head {', '.join(heads)}")
            elif unknown_revisions:
                result = CheckResult(
                    name,
                    ok=True,
                    detail=f"at {', '.join(sorted(unknown_revisions))}, which this build does "
                    f"not know; its head is {', '.join(heads)}",
                )
            else:
                result = CheckResult(
                    name,
                    ok=False,
                    detail=f"at {', '.join(current_revisions)}, behind head {', '.join(heads)} — "
                    "run `druks init-db`.",
                )
            results.append(result)
        return results
    except Exception as error:  # noqa: BLE001 — a read failure is one fail, not a doctor crash
        return [
            CheckResult(name="migrations", ok=False, detail=f"cannot read the migrations: {error}")
        ]


async def check_drukbox(settings: Settings) -> CheckResult:
    if not settings.sandbox.service_url:
        return CheckResult(
            name="drukbox",
            ok=True,
            detail="not configured (deployments: [sandbox].service_url in druks.toml)",
        )
    api = SandboxAPI(
        base_url=settings.sandbox.service_url,
        token=settings.sandbox.service_token.get_secret_value(),
        timeout=settings.sandbox.timeout,
    )
    try:
        report = await api.doctor()
    except Exception as error:  # noqa: BLE001 — surface any SDK/transport failure as fail
        return CheckResult(name="drukbox", ok=False, detail=f"unreachable: {error}")
    finally:
        await api.aclose()
    if report.ok:
        detail = f"{report.active_provider} ok"
        provider = settings.sandbox.default_machine.provider
        if provider and provider != report.active_provider:
            # Drukbox probes its default provider, which is not the one that the boxes use.
            detail += f"; the default machine runs on {provider}"
        return CheckResult(name="drukbox", ok=True, detail=detail)
    failed_check = next(check for check in report.checks if check.status != "ok")
    detail = f"{failed_check.name}: {failed_check.detail}"
    if failed_check.hint:
        detail += f" ({failed_check.hint})"
    return CheckResult(name="drukbox", ok=False, detail=detail)


async def check_sandbox_e2e(settings: Settings) -> CheckResult | list[CheckResult]:
    """Provision a real VM, dial it twice, look for each harness CLI, and call
    Druks' /mcp from it. Costs a VM-minute: opt-in with ``--sandbox``."""
    if not settings.sandbox.service_url:
        return CheckResult(name="sandbox_e2e", ok=True, detail="not configured")
    try:
        return await _sandbox_e2e()
    except Exception as error:  # noqa: BLE001 — doctor reports, never raises
        return CheckResult(name="sandbox_e2e", ok=False, detail=f"{error}")


async def check_declared_sandboxes(settings: Settings) -> CheckResult | list[CheckResult]:
    try:
        declared = get_declared_sandboxes(extra=(Bridge.sandbox, BrowserSession.sandbox))
    except Exception as error:  # noqa: BLE001 — doctor reports, never raises
        return CheckResult(
            name="sandbox_templates",
            ok=False,
            detail=f"could not read declared sandboxes: {error}",
        )

    if not declared:
        return CheckResult(name="sandbox_templates", ok=True, detail="no declared sandboxes")

    results = []
    for setup_script_hash, sandbox in declared.items():
        name = f"sandbox:{setup_script_hash[:12]}"
        # A box boots the template of its machine's provider, so the check reads that one.
        provider = sandbox.get_machine().provider
        where = f" on {provider}" if provider else ""
        detail = f"{sandbox.setup}{where}; hash {setup_script_hash}"
        try:
            template = await sandbox_client.get_template(
                provider=provider,
                base_image=sandbox.get_base_image(),
                setup_script_hash=setup_script_hash,
            )
        except TemplateNotFound:
            result = CheckResult(
                name=name,
                ok=False,
                detail=f"{detail}; missing — run `druks sandboxes build`",
            )
        except Exception as error:  # noqa: BLE001 — one lookup failure is one result
            result = CheckResult(
                name=name,
                ok=False,
                detail=f"{detail}; lookup failed: {error}",
            )
        else:
            ok, pending = {
                "available": (True, False),
                "building": (False, True),
            }.get(template.status, (False, False))
            result = CheckResult(
                name=name,
                ok=ok,
                pending=pending,
                detail=f"{detail}; {template.status}",
            )
        results.append(result)
    return results


async def _sandbox_e2e() -> list[CheckResult]:
    start = time.monotonic()
    binary_results: list[CheckResult] = []
    mcp_url = get_druks_mcp_server(allowed_tools=()).url
    # The box holds this key the way it holds a chat's key, as a placeholder that the
    # proxy swaps on the way to /mcp.
    probe_key = Secret(
        "doctor",
        host=urlparse(mcp_url).hostname,
        auth_variable=_MCP_PROBE_VARIABLE,
        auth_header=BEARER_HEADER,
        auth_prefix=BEARER_PREFIX,
    )
    # The check's box is the box of an agent: the default machine, and the template that
    # holds the agent toolchain. The check does not wait for a build.
    machine = Workflow.sandbox.get_machine()
    template = await get_template_id(Workflow.sandbox, wait=False)
    where = f" on {machine.provider}" if machine.provider else ""
    # Once acquire yields, we own the release.
    async with sandbox_client.acquire(
        machine=machine, template=template, secrets={"druks_doctor": probe_key}
    ) as sandbox:
        host_id = sandbox.id
        try:
            await _doctor_exec(sandbox)
            provision_seconds = time.monotonic() - start
            for harness in get_harnesses():
                result = await sandbox.exec(
                    ["sh", "-c", f"command -v {harness.command}"],
                    timeout=30.0,
                )
                if result.returncode == 0:
                    binary_detail = result.stdout.strip() or f"{harness.command} found"
                else:
                    binary_detail = result.stderr.strip() or f"{harness.command} not found"
                binary_results.append(
                    CheckResult(
                        name=f"sandbox_binary:{harness.name}",
                        ok=result.returncode == 0,
                        detail=binary_detail,
                    )
                )
            # /mcp refuses the probe's key with 401. Any other answer, or none, means that a
            # box cannot reach /mcp, and an agent there runs without Druks tools.
            mcp_answer = await sandbox.exec(
                [
                    "sh",
                    "-c",
                    'curl -sS -o /dev/null -w "%{http_code}" -X POST '
                    f'-H "{BEARER_HEADER}: {BEARER_PREFIX}${_MCP_PROBE_VARIABLE}" '
                    f"{shlex.quote(mcp_url)}",
                ],
                timeout=30.0,
            )
            status = mcp_answer.stdout.strip()
            if status == "401":
                mcp_detail = f"{mcp_url} answered the box"
            else:
                reason = mcp_answer.stderr.strip() or f"answered {status}"
                mcp_detail = f"{mcp_url} from the box: {reason}"
            reattach_start = time.monotonic()
            async with sandbox_client.attach(host_id=host_id) as reattached:
                await _doctor_exec(reattached)
            reattach_seconds = time.monotonic() - reattach_start
        finally:
            await sandbox_client.release(host_id=host_id)
    return [
        CheckResult(
            name="sandbox_e2e",
            ok=True,
            detail=(
                f"provision+dial {provision_seconds:.0f}s · "
                f"reattach {reattach_seconds:.1f}s · host {host_id}{where}"
            ),
        ),
        *binary_results,
        CheckResult(name="sandbox_mcp", ok=status == "401", detail=mcp_detail),
    ]


async def _doctor_exec(sandbox) -> None:
    result = await sandbox.exec(["echo", "doctor"], timeout=30.0)
    if result.returncode:
        raise RuntimeError(result.stderr)


def check_redis(settings: Settings) -> CheckResult:
    parsed = urlparse(settings.redis_url.get_secret_value())
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    try:
        with socket.create_connection((host, port), timeout=2):
            pass
    except OSError as error:
        return CheckResult(name="redis", ok=False, detail=f"{host}:{port} unreachable: {error}")
    return CheckResult(name="redis", ok=True, detail=f"{host}:{port}")


def _defined_capability(module: ModuleType) -> tuple[str, str] | None:
    """The capability a leaf module defines itself, as ``(role, registry key)``,
    or None. A re-export from a canonical role module is already registered."""
    name = module.__name__
    for value in vars(module).values():
        if isinstance(value, type) and issubclass(value, Workflow) and value.__module__ == name:
            return "workflows", value.kind
        if isinstance(value, _Task) and value.module == name:
            return "tasks", value.name
        if (
            isinstance(value, type)
            and issubclass(value, Webhook)
            and not value.abstract
            and value.__module__ == name
        ):
            return "webhooks", f"{value.__module__}.{value.__qualname__}"
        if (
            isinstance(value, type)
            and issubclass(value, Service)
            and not value.abstract
            and value.__module__ == name
        ):
            return "services", value.slug
        if (
            isinstance(value, type)
            and issubclass(value, Channel)
            and value is not Channel
            and value.__module__ == name
        ):
            return "channel", value.name
    return


def check_capability_modules(settings: Settings) -> CheckResult:
    """``autodiscover`` imports only leaf modules named for their role, so a
    capability under another filename never registers. Import each off-canon
    leaf and flag it."""
    packages = [app.package for app in iter_apps()]
    strays: list[str] = []
    for package in packages:
        # The canonical walk first, so an off-canon import below cannot mask a stray.
        autodiscover(package)
        discovered = {
            "workflows": {workflow.kind for workflow in iter_workflows()},
            "webhooks": set(webhook_registry._items),
            "services": set(service_registry._items),
        }
        # Tasks register straight into DBOS's own map — it is their registry.
        discovered["tasks"] = set(_get_or_create_dbos_registry().workflow_info_map)
        package_module = importlib.import_module(package)
        for info in pkgutil.walk_packages(package_module.__path__, prefix=f"{package}."):
            if info.ispkg or info.name.rsplit(".", 1)[-1] in _ROLES:
                continue
            try:
                module = importlib.import_module(info.name)
            except Exception as error:  # noqa: BLE001 — doctor reports, never raises
                strays.append(f"{info.name}: failed to import — {error}")
                continue
            if found := _defined_capability(module):
                role, key = found
                if key not in discovered[role]:
                    strays.append(
                        f"{info.name} defines a {role} but won't be discovered — "
                        f"rename to {role}.py"
                    )
    return CheckResult(
        name="capability_modules",
        ok=not strays,
        detail="; ".join(strays) or "all capability files discoverable",
    )


async def check_apps(settings: Settings) -> list[CheckResult]:
    """Each installed app's settings and own checks, namespaced under it. A
    raise is contained under the app's name."""
    async with _check_engine(settings) as engine, session_scope(engine):
        results: list[CheckResult] = []
        for app in iter_apps():
            if settings_model := app.settings_model:
                try:
                    app_settings = await app.settings()
                    problems = app_settings.clean()
                    for name, listed in (await list_live_choices(settings_model)).items():
                        value = getattr(app_settings, name)
                        if value not in {choice["value"] for choice in listed}:
                            problems[name] = f"{value!r} is not one of the listed choices"
                    detail = "; ".join(
                        f"{settings_model.model_fields[field].title or field}: {message}"
                        for field, message in problems.items()
                    )
                except Exception as error:  # noqa: BLE001 — settings fail, doctor continues
                    results.append(
                        CheckResult(
                            name=f"{app.name}:settings",
                            ok=False,
                            detail=f"check raised: {error}",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            name=f"{app.name}:settings",
                            ok=not problems,
                            detail=detail or "coherent",
                        )
                    )
            for check in app.checks or ():
                results.append(await _run_app_check(app.name, check))
        return results


async def check_skills(settings: Settings) -> CheckResult:
    """Each instruction that lists a skill that no admin added."""
    try:
        async with _check_engine(settings) as engine, session_scope(engine) as session:
            added = await Skill.installed_names(session)
    except Exception as error:  # noqa: BLE001 — a DB-read failure is a fail, not a crash
        return CheckResult(name="skills", ok=False, detail=f"cannot read the skills: {error}")
    absent = []
    for instruction in iter_instructions():
        if missing := sorted(set(instruction.skills or ()) - added):
            absent.append(f"{instruction.id} ({', '.join(missing)})")
    if absent:
        return CheckResult(
            name="skills",
            ok=False,
            pending=True,
            detail=f"not added: {'; '.join(absent)}. Add them in Settings → Skills.",
        )
    return CheckResult(name="skills", ok=True, detail="each listed skill is added")


async def _run_app_check(app_name: str, check) -> CheckResult:
    """A check that raises, or returns no ``CheckResult``, becomes a failing
    result."""
    label = getattr(check, "__name__", repr(check))
    try:
        outcome = check()
        if inspect.iscoroutine(outcome):
            outcome = await outcome
        if not isinstance(outcome, CheckResult):
            raise TypeError(f"check returned {type(outcome).__name__}, expected CheckResult")
    except Exception as error:  # noqa: BLE001 — the check fails, never aborts
        return CheckResult(name=f"{app_name}:{label}", ok=False, detail=f"check raised: {error}")
    return CheckResult(
        name=f"{app_name}:{outcome.name}",
        ok=outcome.ok,
        detail=outcome.detail,
        pending=outcome.pending,
    )


CHECKS = (
    check_webhook_ingress,
    check_service_identities,
    check_installations,
    check_app_permissions,
    check_app_webhook,
    check_provider_credentials,
    check_data_dir,
    check_database,
    check_migrations,
    check_redis,
    check_drukbox,
    check_capability_modules,
    check_apps,
    check_skills,
    check_declared_sandboxes,
)


async def run_checks(settings: Settings, *, sandbox: bool = False) -> list[CheckResult]:
    results: list[CheckResult] = []
    for check in CHECKS:
        outcome = check(settings)
        if inspect.iscoroutine(outcome):
            outcome = await outcome
        results.extend(outcome if isinstance(outcome, list) else [outcome])
    if sandbox:
        outcome = await check_sandbox_e2e(settings)
        results.extend(outcome if isinstance(outcome, list) else [outcome])
    return results


def print_results(results: list[CheckResult]) -> int:
    failures = 0
    pending = 0
    for result in results:
        glyph = "✓" if result.ok else "○" if result.pending else "✗"
        print(f"{glyph}  {result.name:24s}  {result.detail}")
        if result.ok:
            continue
        if result.pending:
            pending += 1
        else:
            failures += 1
    print()
    pending_note = f" ({pending} pending operator setup)" if pending else ""
    if failures:
        print(f"doctor: {failures} check(s) failed{pending_note}.")
        return 1
    if pending:
        print(f"doctor: healthy; {pending} item(s) pending operator setup.")
        return 0
    print("doctor: all checks passed.")
    return 0


def main(*, sandbox: bool = False) -> int:
    config_path = os.environ.get("DRUKS_CONFIG")
    config_source = config_path or ("./druks.toml" if Path("druks.toml").exists() else "env only")
    print(f"doctor: config source: {config_source}")
    try:
        settings = load_settings()
    except Exception as error:  # noqa: BLE001 — Settings can raise any validator error
        print(f"✗  load_settings           {error}")
        print()
        print("doctor: could not load Settings. Fix the configuration and re-run.")
        return 1
    configure_settings(settings)
    try:
        load_installed_apps()
    except Exception as error:  # noqa: BLE001 — an app's own import can raise anything
        print(f"✗  load_installed_apps     {error}")
        print()
        print("doctor: could not load the installed apps. Fix them and re-run.")
        return 1
    return print_results(asyncio.run(run_checks(settings, sandbox=sandbox)))
