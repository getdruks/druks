import asyncio
import hashlib
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncssh
from dbos import StepOptions
from drukbox_sdk import DeletedSandboxHost, Issuer, SandboxAPI, SandboxHost, Secret
from drukbox_sdk.exceptions import (
    SandboxAPIError,
    SandboxCapacityError,
    SandboxNotFoundError,
    SandboxProviderUnavailableError,
    SandboxProvisioningError,
    SandboxResponseError,
    SandboxUnavailableError,
)
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils import uuid7

from druks.durable import engine
from druks.durable.activity import set_run_phase
from druks.durable.engine import _step_engine, step_session
from druks.harnesses.exceptions import HarnessSandboxProvisioningError
from druks.settings import Machine, get_settings

from .constants import (
    MACHINE_LABEL,
    REFRESH_SANDBOX_SECRETS_WORKFLOW,
    SANDBOX_HOST_LEASE_SECONDS,
    TEMPLATE_REQUEST_TIMEOUT_SECONDS,
    WORKFLOW_HOST_LEASE_SECONDS,
    WORKFLOW_HOST_RENEW_SECONDS,
)
from .exceptions import (
    DeletedHostsUnavailableError,
    HostGone,
    SandboxError,
    StaleSecretError,
    TemplateNotFound,
    TemplateUnavailable,
)
from .host import Host
from .layout import get_helper_script_path
from .models import SandboxIdentity

logger = logging.getLogger(__name__)

_DRUKS_SANDBOX_LOCAL_SCRIPT = Path(__file__).parent / "druks-sandbox.sh"

# Errors that mean a fresh VM never became usable. Cancellation and
# programming errors propagate unchanged.
_ACQUIRE_SETUP_REACHABILITY_ERRORS = (
    SandboxError,
    asyncssh.Error,
    OSError,
    TimeoutError,
)


class Client:
    """The drukbox control plane. Use the ``sandbox_client`` singleton. Each method opens
    and closes its own ``SandboxAPI``."""

    @asynccontextmanager
    async def ephemeral(
        self,
        *,
        machine: Machine,
        idempotency_key: str | None = None,
        secrets: dict[str, Secret | Issuer] | None = None,
        template: str | None = None,
        egress: str | None = None,
        identity: SandboxIdentity | None = None,
        lease_seconds: int = SANDBOX_HOST_LEASE_SECONDS,
        env: dict[str, str] | None = None,
    ) -> AsyncIterator[Host]:
        """Acquire, yield, release: for a sandbox bound to one context manager body."""
        host_id = ""
        try:
            async with self.acquire(
                machine=machine,
                idempotency_key=idempotency_key,
                secrets=secrets,
                template=template,
                egress=egress,
                identity=identity,
                lease_seconds=lease_seconds,
                env=env,
            ) as host:
                host_id = host.id
                yield host
        finally:
            if host_id:
                await self.release(host_id=host_id)

    @asynccontextmanager
    async def acquire(
        self,
        *,
        machine: Machine,
        idempotency_key: str | None = None,
        secrets: dict[str, Secret | Issuer] | None = None,
        template: str | None = None,
        egress: str | None = None,
        identity: SandboxIdentity | None = None,
        lease_seconds: int = SANDBOX_HOST_LEASE_SECONDS,
        env: dict[str, str] | None = None,
        wait_seconds: int = SANDBOX_HOST_LEASE_SECONDS,
    ) -> AsyncIterator[Host]:
        """Create a host on the machine and yield it with SSH connected. Exit closes SSH,
        not the VM. ``identity`` binds to the box, or dies when no box comes.
        ``wait_seconds`` bounds the wait for a free slot."""
        key = idempotency_key or str(uuid7())
        api = self._api()
        try:
            settings = get_settings()
            if template:
                # A template names its own image.
                image = None
            else:
                image = settings.sandbox.image
            # Drukbox reaps the host at the end of its lease, which frees the VM of a dead
            # worker too.
            lease = timedelta(seconds=lease_seconds)
            # A slot can take long to open. By default, the longest lease bounds the wait.
            deadline = datetime.now(UTC) + timedelta(seconds=wait_seconds)
            try:
                while True:
                    try:
                        record = await api.create_host(
                            cpu=machine.cpu,
                            env=env,
                            expires_at=datetime.now(UTC) + lease,
                            idempotency_key=key,
                            image=image or None,
                            instance_type=machine.instance_type or None,
                            labels={MACHINE_LABEL: machine.name},
                            memory_gb=machine.memory_gb,
                            provider=machine.provider or None,
                            secrets=secrets,
                            template=template,
                            egress=egress,
                        )
                        break
                    except (SandboxCapacityError, SandboxProviderUnavailableError) as error:
                        # The provider is at its host limit, or unavailable for a moment.
                        # Wait and ask again. A restart waits again, because the wait holds
                        # nothing.
                        if datetime.now(UTC) >= deadline:
                            raise HarnessSandboxProvisioningError(
                                f"sandbox host provisioning failed: {error}"
                            ) from error
                        await set_run_phase("queued_for_vm")
                        await asyncio.sleep(error.retry_after)
                    except (SandboxProvisioningError, SandboxUnavailableError) as error:
                        # The run retries a 502 or a 503 from the control plane. Every other
                        # SDK error is fatal and passes through.
                        raise HarnessSandboxProvisioningError(
                            f"sandbox host provisioning failed: {error}"
                        ) from error
            except BaseException:
                # The next attempt presents a new identity and a new key.
                if identity:
                    await identity.revoke()
                raise
            logger.info("sandbox host created id=%s", record.id)
            if identity:
                await identity.bind(record.id, lease_seconds=lease_seconds)
            key_path = settings.sandbox_keys_dir / record.id
            if record.private_key:
                settings.sandbox_keys_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                key_path.write_text(record.private_key)
                key_path.chmod(0o600)
            host = Host(record=record)
            try:
                await _upload_helper_script(host)
            except _ACQUIRE_SETUP_REACHABILITY_ERRORS as error:
                await host.aclose()
                await self._best_effort_delete(api, record.id)
                key_path.unlink(missing_ok=True)
                raise HarnessSandboxProvisioningError(
                    f"sandbox host {record.id} unreachable during setup: {error}"
                ) from error
            except BaseException:
                await host.aclose()
                await self._best_effort_delete(api, record.id)
                key_path.unlink(missing_ok=True)
                raise
            try:
                yield host
            finally:
                await host.aclose()
        finally:
            await api.aclose()

    async def list_hosts(self) -> list[SandboxHost]:
        """Every host that the control plane has registered, in any status."""
        api = self._api()
        try:
            return await api.list_hosts()
        finally:
            await api.aclose()

    async def create_template(
        self, *, setup_script: str, provider: str | None, base_image: str | None, label: str
    ):
        api = self._api()
        api.timeout = TEMPLATE_REQUEST_TIMEOUT_SECONDS
        try:
            return await api.create_template(
                setup_script=setup_script,
                provider=provider or None,
                base_image=base_image,
                label=label,
            )
        except (SandboxProvisioningError, SandboxUnavailableError) as error:
            raise HarnessSandboxProvisioningError(
                f"sandbox template build failed to start: {error}"
            ) from error
        except SandboxResponseError as error:
            # Drukbox refuses a provider that it does not have, and one that builds no
            # templates. Its answer names the provider.
            raise TemplateUnavailable(
                f"Drukbox refuses to build the sandbox template {label}: {error}"
            ) from error
        finally:
            await api.aclose()

    async def get_template(self, *, provider: str, base_image: str = "", setup_script_hash: str):
        """The template of the script on the provider."""
        api = self._api()
        try:
            templates = await api.list_templates()
        except (SandboxProvisioningError, SandboxUnavailableError) as error:
            raise HarnessSandboxProvisioningError(
                f"sandbox template lookup failed: {error}"
            ) from error
        finally:
            await api.aclose()
        # A template built on another provider does not boot on this one.
        matches = [
            template
            for template in templates
            if template.setup_script_hash == setup_script_hash
            and (not provider or template.provider == provider)
            and (not base_image or template.base_image == base_image)
        ]
        # With no provider in druks.toml, Druks names none, and only Drukbox knows its
        # default one. Templates of one script on two providers then give no answer here.
        if matches and (provider or len({template.provider for template in matches}) == 1):
            return matches[0]
        raise TemplateNotFound(f"sandbox template {setup_script_hash} does not exist")

    async def reload_template(self, template_id: str):
        """The template as Drukbox has it now, for a caller that follows its build."""
        api = self._api()
        try:
            return await api.get_template(template_id)
        except (SandboxProvisioningError, SandboxUnavailableError) as error:
            raise HarnessSandboxProvisioningError(
                f"sandbox template lookup failed: {error}"
            ) from error
        finally:
            await api.aclose()

    @staticmethod
    async def _revoke_identity(host_id: str) -> None:
        """The denial comes first. Its failure does not stop the cleanup behind it."""
        try:
            await SandboxIdentity.revoke_for_host(_step_engine(), host_id)
        except Exception:  # noqa: BLE001 — never raises
            logger.exception("failed to revoke the identity of sandbox host %s", host_id)

    @staticmethod
    async def _best_effort_delete(api: SandboxAPI, host_id: str) -> None:
        await Client._revoke_identity(host_id)
        try:
            await api.delete_host(host_id)
        except SandboxNotFoundError:
            pass
        except (SandboxAPIError, SandboxUnavailableError):
            logger.exception("rollback delete failed for host %s", host_id)

    @asynccontextmanager
    async def attach(self, *, host_id: str) -> AsyncIterator[Host]:
        """Reattach to a host that exists. Raises ``HostGone`` when the VM is gone. SSH
        closes on exit. The VM stays up."""
        api = self._api()
        try:
            try:
                record = await api.get_host(host_id)
            except SandboxNotFoundError as error:
                raise HostGone(f"sandbox host {host_id} no longer exists") from error
            except SandboxUnavailableError as error:
                # Transient: the run retries and reattaches once the service recovers.
                raise HarnessSandboxProvisioningError(
                    f"sandbox host {host_id} lookup failed: {error}"
                ) from error
            host = Host(record=record)
            try:
                yield host
            finally:
                await host.aclose()
        finally:
            await api.aclose()

    async def provision(
        self,
        *,
        machine: Machine,
        idempotency_key: str | None = None,
        secrets: dict[str, Secret | Issuer] | None = None,
        template: str | None = None,
        egress: str | None = None,
        identity: SandboxIdentity | None = None,
        lease_seconds: int = SANDBOX_HOST_LEASE_SECONDS,
        env: dict[str, str] | None = None,
        wait_seconds: int = SANDBOX_HOST_LEASE_SECONDS,
    ) -> Host:
        """Create a host on the machine and return a handle that connects lazily. The
        caller owns ``release``."""
        async with self.acquire(
            machine=machine,
            idempotency_key=idempotency_key,
            secrets=secrets,
            template=template,
            egress=egress,
            identity=identity,
            lease_seconds=lease_seconds,
            env=env,
            wait_seconds=wait_seconds,
        ) as host:
            return host

    async def reattach(self, *, host_id: str) -> Host:
        """The handle of a box that a crashed process left behind, found through its
        identity. A box that is gone loses its identity. The retry then provisions a new box."""
        try:
            async with self.attach(host_id=host_id) as host:
                return host
        except HostGone as error:
            await self._revoke_identity(host_id)
            raise HarnessSandboxProvisioningError(f"sandbox host {host_id} is gone") from error

    @asynccontextmanager
    async def resume(self, *, host_id: str) -> AsyncIterator[Host]:
        """``ephemeral`` for a box that exists: reattach, then release on exit."""
        host = await self.reattach(host_id=host_id)
        try:
            yield host
        finally:
            await host.aclose()
            await self.release(host_id=host_id)

    async def request_refreshes(
        self, session: AsyncSession, secret_id: str, *, except_host_id: str = ""
    ) -> None:
        """Order a refresh on every live box of the secret, except the one whose
        answer carries the new token. A failure is a log line."""
        await self._refresh_secrets(
            [
                (host_id, name)
                for host_id, name in await SandboxIdentity.list_for_secret(session, secret_id)
                if host_id != except_host_id
            ]
        )

    async def refresh_sandbox_secrets(self, secret_id: str) -> None:
        """Order a refresh on the live boxes that hold an older value of the secret
        than the vault row. A box is done when it comes back to the issuer, which records each
        answer. Raises ``StaleSecretError`` while a box has not come back. The caller then asks
        again. No session is open while Drukbox answers."""
        async with step_session() as session:
            boxes = await SandboxIdentity.list_for_secret(session, secret_id, only_stale=True)
        await self._refresh_secrets(boxes)
        async with step_session() as session:
            if boxes := await SandboxIdentity.list_for_secret(session, secret_id, only_stale=True):
                raise StaleSecretError(f"boxes {boxes} still hold an older value of {secret_id}")

    async def _refresh_secrets(self, boxes: list[tuple[str, str]]) -> None:
        api = self._api()
        try:
            errors = await asyncio.gather(
                *(api.refresh_secret(host_id, name) for host_id, name in boxes),
                return_exceptions=True,
            )
        finally:
            await api.aclose()
        for (host_id, name), error in zip(boxes, errors, strict=True):
            if error:
                logger.warning("refresh of %s on box %s failed: %s", name, host_id, error)

    async def set_expiry(self, *, host_id: str, expires_at: datetime) -> None:
        """Set the box lease. The SDK raises if the box does not exist."""
        api = self._api()
        try:
            await api.renew_host(host_id, expires_at=expires_at)
        finally:
            await api.aclose()

    @asynccontextmanager
    async def lease(self, *, host_id: str) -> AsyncIterator[None]:
        """Renew a workflow sandbox and its identity while the caller uses them."""

        async def renew() -> None:
            expires_at = datetime.now(UTC) + timedelta(seconds=WORKFLOW_HOST_LEASE_SECONDS)
            try:
                await self.set_expiry(host_id=host_id, expires_at=expires_at)
            except (SandboxAPIError, SandboxUnavailableError) as error:
                raise HarnessSandboxProvisioningError(
                    f"sandbox host {host_id} lease renewal failed: {error}"
                ) from error
            await SandboxIdentity.set_expiry_for_host(_step_engine(), host_id, expires_at)

        # A stop signal, not a cancel: a renewal in flight finishes its write.
        finished = asyncio.Event()

        async def renew_while_active() -> None:
            while True:
                try:
                    await asyncio.wait_for(finished.wait(), WORKFLOW_HOST_RENEW_SECONDS)
                    return
                except TimeoutError:
                    pass
                try:
                    await renew()
                except HarnessSandboxProvisioningError:
                    # The lease outlasts several missed ticks. The next tick tries again.
                    logger.warning("lease renewal of sandbox host %s failed", host_id)

        await renew()
        renewal = asyncio.create_task(renew_while_active())
        try:
            yield
        finally:
            finished.set()
            await renewal

    async def release(self, *, host_id: str) -> None:
        """Terminate the VM. It never raises. The identity dies first. The denial then never
        waits on the VM."""
        api = self._api()
        settings = get_settings()
        try:
            await self._revoke_identity(host_id)
            try:
                await api.delete_host(host_id)
            except SandboxNotFoundError:
                pass
            except Exception:  # noqa: BLE001 — never raises
                logger.exception("failed to delete sandbox host %s", host_id)
            key_path = settings.sandbox_keys_dir / host_id
            try:
                key_path.unlink(missing_ok=True)
            except OSError as error:
                logger.warning("failed to unlink sandbox key %s: %s", key_path, error)
        finally:
            await api.aclose()

    async def list_deleted_hosts(
        self, *, since: datetime, until: datetime
    ) -> list[DeletedSandboxHost]:
        """The hosts that Druks made and that Drukbox deleted at or after ``since`` and
        before ``until``, oldest first. Raises ``DeletedHostsUnavailableError`` when Drukbox
        does not list them."""
        if not get_settings().sandbox.service_url:
            return []
        api = self._api()
        try:
            hosts = await api.list_deleted_hosts(since=since, until=until)
        except (SandboxAPIError, SandboxUnavailableError) as error:
            raise DeletedHostsUnavailableError(
                f"Drukbox did not list the deleted boxes: {error}. Check that Drukbox runs, "
                "that its build lists deleted boxes, and that it accepts the sandbox service "
                "token."
            ) from error
        finally:
            await api.aclose()
        # An admin key lists every caller's hosts. The machine label marks those of Druks.
        return [host for host in hosts if host.activated_at and MACHINE_LABEL in host.labels]

    def _api(self) -> SandboxAPI:
        settings = get_settings()
        return SandboxAPI(
            base_url=settings.sandbox.service_url,
            token=settings.sandbox.service_token.get_secret_value(),
            timeout=settings.sandbox.timeout,
        )


# What Drukbox accepts as an Idempotency-Key.
_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_\-:.]{1,255}")


def provisioning_key(*parts: str) -> str:
    """The Idempotency-Key of a box, which joins the parts with `:`. Drukbox refuses some
    keys, such as a DBOS schedule run id with `+00:00` or a long id. Such a key becomes its
    accepted characters plus a hash of the whole key. Two keys then never collide. A retry of the
    same run still finds its box. An accepted key stays as it is."""
    key = ":".join(part for part in parts if part)
    if _IDEMPOTENCY_KEY.fullmatch(key):
        return key
    digest = hashlib.sha256(key.encode()).hexdigest()[:16]
    readable = re.sub(r"[^A-Za-z0-9_\-:.]", "-", key)[: 255 - len(digest) - 1]
    return f"{readable}.{digest}"


async def _upload_helper_script(host: Host) -> None:
    helper_path = get_helper_script_path(host.ssh_username)
    await host.upload_file(
        local=_DRUKS_SANDBOX_LOCAL_SCRIPT,
        remote=helper_path,
    )
    await host.exec(["chmod", "755", helper_path], timeout=10.0)


sandbox_client = Client()

# Eight attempts, 2 seconds apart at first and then twice as long each time. The waits
# add up to about four minutes, which outlasts a Drukbox restart.
_REFRESH_RETRIES: StepOptions = {
    "retries_allowed": True,
    "max_attempts": 8,
    "interval_seconds": 2.0,
}


@engine.workflow(name=REFRESH_SANDBOX_SECRETS_WORKFLOW)
async def refresh_sandbox_secrets(secret_id: str) -> None:
    """Refresh a vault row's secret in the live sandboxes that hold an older value,
    after a change to the row commits. The step runs again while a sandbox is still stale.
    The workflow fails when its attempts run out."""
    await engine.run_step(_REFRESH_RETRIES, sandbox_client.refresh_sandbox_secrets, secret_id)
