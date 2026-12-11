import json
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import asyncssh
from drukbox_sdk.exceptions import SandboxNotFoundError

from druks.accounts.models import Account, PersonalAccessToken
from druks.database import session_scope
from druks.exceptions import NoMachineFitsError
from druks.locks import lock
from druks.mcp.constants import RIG_SERVER_NAME
from druks.mcp.helpers import get_bearer_token_env_var
from druks.mcp.inbound import get_druks_account_token, get_druks_mcp_server
from druks.redis import get_client
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.settings import get_settings

from . import constants, exceptions
from .client import provisioning_key, sandbox_client
from .datastructures import McpServer, Sandbox
from .host import Host
from .layout import get_remote_home, get_rig_bind_script_path
from .models import SecretRef


@dataclass
class AgentRig:
    """A run's rig and the run's key for the rig tool. Every call of the run holds the key."""

    key_prefix: str
    run_id: str
    cpu: int | None
    memory_gb: int | None
    env: dict[str, str]
    lease_seconds: int
    # The provider that the rig's sandbox names, for its box and its template. None: the
    # rig's machine picks the box's provider.
    provider: str | None = None
    # The name of the rig's box, which picks its machine.
    box: str = ""
    # The operator's choice of machine for the rig.
    machine: str = ""
    # The image of the rig and the box of the call that can use the rig.
    template: str = ""
    host_id: str = ""

    @classmethod
    @asynccontextmanager
    async def lend(
        cls,
        sandbox: Sandbox,
        *,
        box: str,
        account_id: str | None,
        run_id: str,
        is_allowed: bool,
        lease_seconds: int,
    ):
        """Yield the server of the rig tool, its secret, and the rig. A call that
        ``is_allowed`` can use the tool from ``save`` to the end of the block."""
        variable = get_bearer_token_env_var(RIG_SERVER_NAME)
        server = McpServer(
            name=RIG_SERVER_NAME,
            url=get_druks_mcp_server(allowed_tools=constants.RIG_TOOLS).url,
            bearer_token_env_var=variable,
        )
        # The key commits on its own, because the box fetches it while the transaction of the
        # agent step is still open.
        async with session_scope() as db:
            account = await Account.get_for_run(db, account_id)
            key = await get_druks_account_token(
                db, account.id, constants.RIG_TOOLS, name=f"{RIG_SERVER_NAME} {run_id}"
            )
            key_id, key_prefix = key.id, key.identity["token_prefix"]
        secret = SecretRef(
            name=variable.lower(), secret_id=key_id, host=urlsplit(server.url).hostname
        )
        rig = cls(
            key_prefix,
            run_id=run_id,
            cpu=sandbox.cpu,
            memory_gb=sandbox.memory_gb,
            env=sandbox.env,
            lease_seconds=lease_seconds,
            provider=sandbox.provider,
            box=box,
            machine=sandbox.machine,
        )
        if is_allowed:
            # The rig tool tells the agent when no machine fits the rig.
            with suppress(NoMachineFitsError):
                rig.template = (await sandbox.build(label=sandbox.setup, box=box)).id
            # A warm box that an earlier call bound can still reach the run's rig without the
            # tool. The rig thus lives on for this call.
            await rig._renew()
        try:
            yield server, secret, rig
        finally:
            # From here on the tool refuses the key.
            await get_client().delete(rig.record_key)

    @classmethod
    async def get_for_key(cls, key_prefix: str) -> "AgentRig":
        """The rig that the key can ask for. Raises when no call can use it."""
        if record := await get_client().get(f"{constants.AGENT_RIG_KEY_PREFIX}{key_prefix}"):
            return cls(**json.loads(record))
        raise exceptions.AgentRigGoneError

    @property
    def record_key(self) -> str:
        return f"{constants.AGENT_RIG_KEY_PREFIX}{self.key_prefix}"

    @property
    def run_key(self) -> str:
        return f"{constants.RUN_RIG_KEY_PREFIX}{self.run_id}"

    async def save(self, host_id: str) -> None:
        """Let the rig tool bind the call's box to the rig, until the call ends."""
        self.host_id = host_id
        await get_client().set(self.record_key, json.dumps(asdict(self)), ex=self.lease_seconds)

    async def provision(self) -> None:
        """Make the run's rig or find the one that it has. Then bind the call's box to it.
        A lock takes one request of a run at a time, so that a run never gets two rigs.
        Raises ``NoMachineFitsError`` when no machine fits the rig."""
        redis = get_client()
        async with lock(f"lock:{self.run_key}"):
            if not (rig_id := await self._renew()):
                # The idempotency key names the run. A retry of this request then finds the
                # same rig. The tool must answer in the time limit of the agent's CLI. Thus, it
                # waits for no free machine.
                machine = get_settings().sandbox.get_machine(
                    self.box,
                    provider=self.provider,
                    cpu=self.cpu,
                    memory_gb=self.memory_gb,
                    choice=self.machine,
                )
                host = await sandbox_client.provision(
                    machine=machine,
                    idempotency_key=provisioning_key(self.run_id, "rig"),
                    template=self.template,
                    lease_seconds=self.lease_seconds,
                    env=self.env or None,
                    wait_seconds=0,
                )
                rig_id = host.id
                await host.aclose()
                await redis.set(self.run_key, rig_id, ex=self.lease_seconds)
            if not await redis.exists(self.record_key):
                # The call ended while Druks made the rig. No later release reaches this rig.
                await self.release()
                raise exceptions.AgentRigGoneError
            try:
                async with (
                    sandbox_client.attach(host_id=self.host_id) as box,
                    sandbox_client.attach(host_id=rig_id) as rig,
                ):
                    await self.bind(box, rig)
            except exceptions.HostGone:
                raise exceptions.AgentRigGoneError from None

    async def bind(self, box: Host, rig: Host) -> None:
        """Bind the box to the rig in one direction. `ssh rig` works on the box. The rig can
        open no connection to the box."""
        for host in (box, rig):
            await host.upload_file(
                local=Path(__file__).with_name("druks-rig-bind.sh"),
                remote=get_rig_bind_script_path(host.ssh_username),
                mode=0o755,
            )
        await box.upload_file(
            local=Path(__file__).with_name("druks-rig.sh"),
            remote=f"{get_remote_home(box.ssh_username)}/rig",
            mode=0o755,
        )
        key = await self._exec_bind(box, "key")
        address = await self._exec_bind(rig, "serve", key)
        # The rig runs code that Druks does not trust. The box's shell reads the address in
        # its ssh config.
        if not constants.TAILCAT_ADDRESS_PATTERN.fullmatch(address):
            raise exceptions.RigBindError(
                "Binding to the rig failed: the rig gave no tailcat address."
            )
        await self._exec_bind(box, "connect", address)

    async def release(self) -> None:
        """Remove the run's rig, if it has one. The key stays for the run's next calls."""
        if rig_id := await get_client().getdel(self.run_key):
            await sandbox_client.release(host_id=rig_id.decode())

    async def revoke(self) -> None:
        """End the key, when the run ends."""
        async with session_scope() as db:
            await (await PersonalAccessToken.get_for_prefix(db, self.key_prefix)).revoke()
            # The run released its boxes first, so no sandbox holds the key. This revoke
            # queues no refresh: the run ends in its workflow body, where DBOS refuses one.
            await VaultSecret.revoke_tokens(db, Audience.mcp(f"{RIG_SERVER_NAME} {self.run_id}"))

    async def _renew(self) -> str:
        """Extend the run's rig to the end of this call's lease. The rig's id, or "" when the
        run has no rig."""
        redis = get_client()
        if not (held := await redis.get(self.run_key)):
            return ""
        try:
            await sandbox_client.set_expiry(
                host_id=held.decode(),
                expires_at=datetime.now(UTC) + timedelta(seconds=self.lease_seconds),
            )
        except SandboxNotFoundError:
            # Drukbox removes a rig at the end of its lease. A new rig then replaces it.
            return ""
        await redis.expire(self.run_key, self.lease_seconds)
        return held.decode()

    @staticmethod
    async def _exec_bind(host: Host, *args: str) -> str:
        try:
            # A step can download tailcat first. `serve` then waits for the rig's address.
            completed = await host.exec(
                [get_rig_bind_script_path(host.ssh_username), *args], timeout=120.0
            )
        except (asyncssh.Error, OSError, TimeoutError) as error:
            raise exceptions.RigBindError(f"Binding to the rig failed: {error}") from error
        if completed.returncode:
            raise exceptions.RigBindError(
                f"Binding to the rig failed: {(completed.stderr or completed.stdout).strip()}"
            )
        return completed.stdout.strip()
