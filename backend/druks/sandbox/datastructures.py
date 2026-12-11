import hashlib
import inspect
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from druks.settings import Machine, get_settings

from .exceptions import SetupScriptError

if TYPE_CHECKING:
    from drukbox_sdk import SandboxTemplate

    from druks.durable.enums import AgentCallStatus
    from druks.harnesses.exceptions import HarnessError

    from .host import Host

Hook = Callable[[], Awaitable[str]]


class Profile(BaseModel):
    """A repo's VM image and env, from ``.druks/<app>/config.yml``."""

    model_config = {"frozen": True, "extra": "forbid"}

    image: str | None = None
    env: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class Sandbox:
    # Path of the setup script beside the module of the class that declares the
    # sandbox, by convention under ``sandboxes/``.
    setup: str
    # A provider that the box runs on, such as the browser's docker, unless a pin of the box
    # names its machine. None runs the box on its machine.
    provider: str | None = None
    # The setup script itself, for a script that is not a file beside a module, such as one
    # that a repository holds. ``setup`` then names where the script came from.
    script: str = ""
    # The size of a rig, the second box that a workspace's ``get_rig`` returns. The rig runs
    # on the first machine that fits it, or at this size when the installation declares no
    # machines. None runs it on the default machine. A workflow's own sandbox takes no size,
    # because the box of an agent has the same size for every workflow.
    cpu: int | None = None
    memory_gb: int | None = None
    # The name of the machine that the operator chose for a rig. It wins over the size, and a
    # pin on the rig's box wins over it. A name that no machine has does not count. A
    # workflow's own sandbox takes no machine, for the same reason that it takes no size.
    machine: str = ""
    # Whether the agent toolchain runs before the setup. None lets Druks decide: a
    # workflow's box and chat's box get it, and a rig runs only its own setup.
    toolchain: bool | None = None
    # Set when the box boots. The values are not secrets.
    env: dict[str, str] = field(default_factory=dict, compare=False)
    module: str = field(init=False, compare=False, default="")

    def __set_name__(self, owner: type, attr: str) -> None:
        object.__setattr__(self, "module", owner.__module__)

    def read_setup_script(self) -> bytes:
        if self.script:
            script = self.script.encode()
        elif not self.module:
            raise SetupScriptError(f"sandbox setup {self.setup!r} is not declared on a class")
        else:
            path = Path(inspect.getfile(sys.modules[self.module])).parent / self.setup
            try:
                script = path.read_bytes()
            except OSError as error:
                raise SetupScriptError(
                    f"sandbox setup {self.setup!r} cannot be read: {error}"
                ) from error
        if self.toolchain:
            # The toolchain runs in a shell of its own, so its ``set -eu`` stays out of the
            # setup that follows. Its files link to deploy/sandbox, which the sandbox image
            # builds from.
            lines = [b"druks_toolchain=$(mktemp -d)\n"]
            for name in ("toolchain.sh", "package.json", "package-lock.json"):
                content = (Path(__file__).with_name("toolchain") / name).read_bytes().rstrip(b"\n")
                lines.append(
                    b"cat > \"$druks_toolchain/%s\" <<'DRUKS_TOOLCHAIN'\n%s\nDRUKS_TOOLCHAIN\n"
                    % (name.encode(), content)
                )
            lines.append(b'sh "$druks_toolchain/toolchain.sh" || exit 1\n')
            lines.append(b'rm -rf "$druks_toolchain"\n')
            script = b"".join(lines) + script
        return script

    @property
    def setup_script_hash(self) -> str:
        # Drukbox keys a template by this hash, the provider, and the base image. The
        # script holds the toolchain, so a change to the toolchain builds a new template.
        return hashlib.sha256(self.read_setup_script()).hexdigest()

    def get_base_image(self, provider: str) -> str:
        # The installation image belongs to the default machine's provider. A template on
        # another provider, or on the provider that its sandbox names, builds on that
        # provider's default image. A pin can move the box of such a sandbox to the default
        # machine, where it builds on the installation image as every other box does.
        sandbox = get_settings().sandbox
        if provider == self.provider or provider != sandbox.default_machine.provider:
            return ""
        return sandbox.image

    def get_machine(self, box: str, *, choice: str = "") -> Machine:
        """The machine of the box that runs this sandbox, such as ``agent`` or ``<app>.rig``.
        ``choice`` is the operator's pick for the box. The sandbox's own ``machine`` wins
        over it. Raises ``NoMachineFitsError`` when no machine fits the sandbox's size."""
        return get_settings().sandbox.get_machine(
            box,
            provider=self.provider,
            cpu=self.cpu,
            memory_gb=self.memory_gb,
            choice=self.machine or choice,
        )

    async def build(
        self, *, label: str, box: str, choice: str = "", until_built: bool = True
    ) -> "SandboxTemplate":
        """The template of this sandbox on the provider of the box's machine, such as
        ``<app>.rig``. The same script builds once on each provider, because Drukbox keys a
        template by its script and its provider. With ``until_built``, a build that fails
        raises ``TemplateUnavailable``. Without it, the template comes back as the build
        starts. Raises ``NoMachineFitsError`` when no machine fits the sandbox's size."""
        # The templates module imports this one.
        from .templates import build_template  # noqa: PLC0415

        machine = self.get_machine(box, choice=choice)
        return await build_template(
            self, label=label, provider=machine.provider, until_built=until_built
        )


@dataclass(frozen=True)
class AgentResult:
    """The result of one agent execution: what ``Host.run_agent`` returns. The agent call
    records it as an ``AgentCall`` and parses ``output``."""

    output: Any
    run_id: str
    sandbox_host_id: str
    model: str
    # The agent (registry id) that this execution ran for. It labels the failure and the
    # recorded AgentCall.
    agent: str
    status: "AgentCallStatus"
    started_at: datetime
    cost_usd: float | None = None
    cost_metadata: dict[str, Any] | None = None
    error: "HarnessError | None" = None

    @property
    def last_error(self) -> str | None:
        if self.error:
            return f"{self.agent}: {type(self.error).__name__}: {self.error}"
        return


@dataclass
class HarnessRunResult:
    """The raw outcome of one CLI execution in the VM: what ``Host._start_run`` returns and
    a harness's ``parse`` reads."""

    returncode: int
    stdout: bytes
    stderr: bytes
    unasked_hooks: tuple[str, ...] = ()
    timed_out: bool = False
    cancelled: bool = False


@dataclass(frozen=True)
class AgentInvocation:
    """A CLI invocation that is ready for ``Host._start_run``. A harness's
    ``build_invocation`` makes it. The harness only plans. It never touches the live
    sandbox that runs the command. ``env`` values go only to the exec environment, which
    keeps each secret out of ``args``."""

    name: str
    args: tuple[str, ...]
    stdin: bytes
    credentials: "Credentials"
    env: dict[str, str] | None = None
    cwd: str | None = None
    extra_artifact_filenames: tuple[str, ...] = ()


@dataclass(frozen=True)
class McpServer:
    """A streamable-HTTP MCP server that the agent talks to. It holds no secret value. The
    bearer token and each secret header value are box entries behind the named environment
    variables, which the harness reads at runtime. It carries only the declared headers
    that are not secret."""

    name: str
    url: str
    # "" when the server carries no Authorization bearer. Its auth, if any, is in the
    # declared headers.
    bearer_token_env_var: str = ""
    # Non-secret declared headers, emitted inline: header name -> value.
    headers: dict[str, str] = field(default_factory=dict)
    # Secret declared headers: header name -> the environment variable that holds its value.
    env_headers: dict[str, str] = field(default_factory=dict)

    def get_request_headers(self) -> dict[str, str]:
        """The headers that a request to the server carries, each secret one as a ${VAR}
        placeholder."""
        headers = dict(self.headers)
        if self.bearer_token_env_var:
            headers["Authorization"] = f"Bearer ${{{self.bearer_token_env_var}}}"
        for header, env_var in self.env_headers.items():
            headers[header] = f"${{{env_var}}}"
        return headers


@dataclass(frozen=True)
class SandboxSecret:
    """A secret that a workspace's box holds as a placeholder. ``secret_id`` names the vault
    row that the issuer answers from. ``resources`` names what its one token covers: the
    repositories of an App key, or the scopes of a sign-in. A ``host`` makes it a custom
    entry: the proxy swaps the placeholder in the request header at that host. The box
    reads the placeholder from ``name.upper()``. Drukbox knows ``github.com``, which is its
    GitHub service."""

    name: str
    secret_id: str
    resources: tuple[str, ...] = ()
    host: str = ""


@dataclass(frozen=True)
class SandboxMcpServer:
    """An MCP server that a workspace's box reaches. ``secret_id`` names the vault row that
    the box's entry issues from. ``resources`` names what its one token covers. A server
    with no ``secret_id`` is this installation, whose token Druks mints for the run's
    account, limited to ``allowed_tools``. It owns its name: Druks does not deliver a
    registry entry of the same name."""

    name: str
    url: str
    secret_id: str = ""
    resources: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class HomeFile:
    """Rendered content that Druks writes at a home-relative path. It is never staged on
    the host."""

    path: str
    content: str

    async def push(self, host: "Host", home: str) -> None:
        await host.write_secret(secret=self.content, remote=f"{home}/{self.path}")


@dataclass(frozen=True)
class HomeCopy:
    """A host file or tree that Druks copies to a home-relative path. Druks skips what the
    host lacks, because config is optional and the CLIs make their own defaults."""

    path: str
    source: Path
    # None ships the whole tree. A tuple ships only those entries of it. An empty tuple
    # ships only the directory.
    members: tuple[str, ...] | None = None

    async def push(self, host: "Host", home: str) -> None:
        remote = f"{home}/{self.path}"
        # A Docker bind mount whose host file never existed leaves a directory at a file's
        # path. is_file() keeps that directory out.
        if self.source.is_file():
            await host.upload_file(local=self.source, remote=remote)
        elif self.source.is_dir():
            await host.upload_dir(local=self.source, remote=remote, members=self.members)


@dataclass(frozen=True)
class Credentials:
    """What lands in the sandbox home before the CLI runs."""

    home: tuple[HomeFile | HomeCopy, ...] = ()
