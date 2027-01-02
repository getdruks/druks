import functools
import logging
import shlex
import subprocess
from collections.abc import Sequence
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.db import db_session
from druks.durable.engine import step_session
from druks.durable.exceptions import FatalError, WorkflowError
from druks.mcp import models as mcp_models
from druks.mcp.constants import TOKEN_ENV_PREFIX
from druks.mcp.enums import Credential, IdentityMode, Toolkit
from druks.mcp.exceptions import MissingGrantError, MissingTokenError
from druks.mcp.helpers import get_bearer_token_env_var
from druks.mcp.inbound import get_druks_account_token
from druks.sandbox import repo as checkout
from druks.sandbox.client import sandbox_client
from druks.sandbox.datastructures import (
    AgentResult,
    McpServer,
    Sandbox,
    SandboxMcpServer,
    SandboxSecret,
)
from druks.sandbox.exceptions import ExecFailed
from druks.sandbox.layout import get_repo_root
from druks.sandbox.models import SecretRef
from druks.services.github import Github

if TYPE_CHECKING:
    from druks.harnesses.base import Harness
    from druks.harnesses.datastructures import Manifest
    from druks.sandbox.host import Host

logger = logging.getLogger(__name__)


class Workspace:
    """The place where an agent works: a box, what must be in it before the agent starts,
    and how Druks runs the agent there. The classmethods answer what the box is from the
    subject alone, before it exists. ``prepare()`` readies it."""

    def __init__(self, subject) -> None:
        # What the run is about. It is None for a workflow about nothing.
        self.subject = subject
        self._host: Host | None = None
        # Core sets it once the box is prepared. A second clone would discard the agent's work.
        self.is_ready = False

    @classmethod
    async def get_skills(cls, subject) -> tuple[str, ...]:
        # The skills that the box gets beside the enabled catalog. The manifest records them.
        return ()

    async def prepare(self) -> None:
        """Put on the box what the agent needs: an upload, a clone, a wrapper.
        Reads and calls work here, each a unit of work of its own."""

    @property
    def host(self) -> "Host":
        # Core sets it once the box is up. Author code never does.
        if self._host:
            return self._host
        raise WorkflowError("the box is not up yet: act on it in prepare()")

    @host.setter
    def host(self, host: "Host") -> None:
        self._host = host

    @property
    def host_id(self) -> str:
        return self.host.id

    @property
    def repo(self) -> str | None:
        """The repository that the box clones. None for a workspace with no checkout."""
        return None

    def get_agent_run_kwargs(self, **kwargs) -> dict:
        # Override to add what the run needs on this workspace, such as add_dirs.
        return kwargs

    def get_env(self) -> dict[str, str]:
        """The environment variables that every agent call on this workspace gets."""
        return {}

    @classmethod
    async def get_mcp_servers(cls, subject) -> tuple[SandboxMcpServer, ...]:
        # Override to declare this workspace's servers and the vault row that each one
        # issues through. Druks reads them before the box exists. Base: none.
        return ()

    @classmethod
    async def get_rig(cls, subject) -> Sandbox | None:
        # The rig of the subject: a second, bigger box that an agent of an instruction
        # with ``allow_rig=True`` can ask for, to run heavy commands on. Its setup script
        # installs what the commands need. Its machine gives its size. Base: none.
        return None

    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        # The secrets that a box of this workspace fetches, beyond its profile's. Druks reads
        # them from the subject alone, before the box exists. Base: none.
        return []

    @classmethod
    async def get_secret_refs(cls, subject) -> list[SecretRef]:
        return [SecretRef.from_secret(secret) for secret in await cls.get_secrets(subject)]

    async def exec(
        self, command: list[str], *, timeout: float, stdin: str = ""
    ) -> subprocess.CompletedProcess[str]:
        """Run the command in the workspace's working directory. The command reads
        ``stdin`` to its end."""
        # A new box has no working directory. The agent path makes it the same way.
        await self.host.exec(["mkdir", "-p", self.working_directory], timeout=10.0)
        return await self.host.exec(
            command, cwd=self.working_directory, timeout=timeout, stdin=stdin
        )

    @property
    def working_directory(self) -> str:
        """The directory of the box where ``exec`` runs a command."""
        return self.host.work_root

    async def prepare_folder(self) -> None:
        """Empty the folder of the agent, in a box that agents share. Druks calls it
        before each call that starts an agent there, after ``prepare()`` readied the box
        for the first of them. The call then finds no file of the call before it."""
        folder = shlex.quote(self.host.work_root)
        result = await self.host.exec(
            ["sh", "-c", f"rm -rf {folder} && mkdir -p {folder}"], timeout=60.0
        )
        if result.returncode:
            raise ExecFailed(
                f"failed to empty the folder of the agent: "
                f"exit={result.returncode} stderr={result.stderr.strip()}",
                exit_code=result.returncode,
            )

    async def run_agent(
        self,
        *,
        harness: "Harness",
        manifest: "Manifest",
        timeout: int,
        identity: dict | None,
        include_apps: bool,
        **kwargs,
    ) -> AgentResult:
        run_kwargs = self.get_agent_run_kwargs(extra_env=self.get_env(), **kwargs)
        return await self.host.run_agent(
            harness,
            manifest,
            timeout=timeout,
            identity=identity,
            include_apps=include_apps,
            **run_kwargs,
        )

    @classmethod
    async def get_all_mcp_servers(
        cls,
        session: AsyncSession,
        subject,
        account_id: str | None,
        *,
        skip_unauthenticated: bool = False,
        services: Sequence[str] | None = None,
    ) -> tuple[tuple[McpServer, ...], list[SecretRef]]:
        """Return the MCP servers that a box of this workspace reaches, as the harness names
        them. Also return the secret refs of the box's entries, one for each bearer and
        secret header. The workspace's servers come first and own their names. Druks
        neither resolves nor delivers a registry entry of the same name. A registry server
        that cannot authenticate fails here, before the box exists. It does not fail when
        each account keys or connects it for itself, or when ``skip_unauthenticated`` leaves
        it out. ``services`` keeps only the registry servers that a saved agent lists, each
        by the slug of the service that owns its host, or else by its own name. The
        workspace's servers always stay."""
        workspace_servers = await cls.get_mcp_servers(subject)
        workspace_names = {server.name for server in workspace_servers}
        if len(workspace_names) != len(workspace_servers):
            # The emitted harness config has one key for each name. A duplicate name breaks
            # the parse of the VM's config in the middle of the run.
            raise ValueError(
                f"duplicate workspace MCP server names among {sorted(workspace_names)}. "
                "Give each server its own name."
            )
        servers = []
        refs = []
        for server in workspace_servers:
            variable = get_bearer_token_env_var(server.name)
            servers.append(
                McpServer(name=server.name, url=server.url, bearer_token_env_var=variable)
            )
            if server.secret_id:
                secret_id = server.secret_id
            else:
                account = await Account.get_for_run(session, account_id)
                row = await get_druks_account_token(
                    session, account.id, server.allowed_tools or Toolkit.ALL
                )
                secret_id = row.id
            refs.append(
                SecretRef(
                    name=variable.lower(),
                    secret_id=secret_id,
                    resources=list(server.resources),
                    host=urlsplit(server.url).hostname,
                    access=server.access,
                )
            )
        owner = await Account.get_secrets_owner(session, account_id)
        run_account = owner.id if owner else None
        accesses = await mcp_models.McpServer.list_access(session, run_account)
        accesses = [access for access in accesses if access.is_enabled]
        if skip_unauthenticated:
            accesses = [access for access in accesses if access.has_token]
        # ast-grep-ignore: rule-2 -- An empty list keeps no registry server; None keeps all.
        if services is not None:
            accesses = [
                access for access in accesses if (access.service or access.name) in services
            ]
        catalog = await Catalog.current(session)
        for access in accesses:
            name = access.name
            if name in workspace_names:
                continue
            host = urlsplit(access.url).hostname
            # A pasted service login rides as a header row and a grant as a bearer, each
            # loud when the account has none. The installed app's login rides as a bearer
            # that the service issues for the server. A server without OAuth rides its
            # header rows, loud when it has none.
            bearer_token_env_var = ""
            secret_headers = access.secret_headers
            pasted_login = access.credential == Credential.SERVICE_LOGIN and not (
                await catalog.services[access.service].get_grant(session)
            )
            if pasted_login:
                login = await mcp_models.McpServer.store_login(
                    session, name, access.secret, run_account
                )
                secret_headers = {login.header: login}
            elif access.secret:
                bearer_token_env_var = get_bearer_token_env_var(name)
                refs.append(
                    SecretRef(
                        name=bearer_token_env_var.lower(),
                        secret_id=access.secret.id,
                        host=host,
                    )
                )
            elif access.credential != Credential.HEADERS:
                if access.identity_mode == IdentityMode.PER_USER:
                    # The account has connected no grant of its own. Its box goes without the
                    # server. The call's manifest records the server as declared but not
                    # delivered.
                    continue
                raise MissingGrantError(name, run_account)
            elif not secret_headers:
                if access.identity_mode == IdentityMode.PER_USER:
                    # The account has set no key of its own. Its box goes without the server.
                    continue
                raise MissingTokenError(name)
            env_headers = {}
            for index, (header, secret) in enumerate(secret_headers.items()):
                variable = f"{TOKEN_ENV_PREFIX}{name.upper()}_HEADER_{index}"
                env_headers[header] = variable
                refs.append(SecretRef(name=variable.lower(), secret_id=secret.id, host=host))
            servers.append(
                McpServer(
                    name=name,
                    url=access.url,
                    bearer_token_env_var=bearer_token_env_var,
                    headers=dict(access.headers),
                    env_headers=env_headers,
                )
            )
        return tuple(servers), refs


class RepoWorkspace(Workspace):
    """A VM with the subject's ``repo`` cloned at its ``ref``, or at the default branch when
    the ref is None. Druks clones it again when it prepares the box. Drukbox points git and
    ``gh`` at the placeholder that the box holds in ``GH_TOKEN``. The Druks issuer answers
    with the token of the GitHub identity that this workspace names."""

    # The GitHub identity that the box's git and gh act as: a connected service.
    github: ClassVar[type[Github]] = Github
    # What the token can do: ``read``, or ``write`` for a box that pushes or writes to GitHub.
    github_access: ClassVar[str] = "read"

    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        # A service that is not connected fails here, before the box exists.
        return [await cls.github.get_sandbox_secret((subject.repo,), access=cls.github_access)]

    @property
    def repo_path(self) -> str:
        return get_repo_root(self.host.ssh_username, self.host.agent_folder)

    @property
    def working_directory(self) -> str:
        return self.repo_path

    @property
    def repo(self) -> str:
        return self.subject.repo

    @property
    def ref(self) -> str | None:
        return self.subject.ref

    @property
    def commit(self) -> str | None:
        # The commit that the clone moves the default branch to. None follows ``ref``.
        return None

    async def clone(self) -> None:
        repo, ref = self.repo, self.ref
        logger.info("cloning %s at %s into %s", repo, ref or "the default branch", self.repo_path)
        ensure = functools.partial(
            checkout.ensure,
            self.host,
            repo_url=f"https://github.com/{repo}",
            ref=ref,
            target_path=self.repo_path,
            commit=self.commit,
        )
        try:
            await ensure()
        except ExecFailed as error:
            # GitHub's answer to a token that no longer reaches the repo. The vault and each
            # box's exchange keep that token until it expires. Drop both, then try once with
            # a new token.
            if "Repository not found" not in str(error):
                raise
            # The token swap is one unit of work.
            async with step_session() as session:
                installation = await (await self.github.get_app_client()).get_installation(repo)
                if installation.permissions.contents:
                    await self.github.revoke_tokens(repo)
                    secret = await self.github.get()
                    await sandbox_client.request_refreshes(session, secret.id)
                else:
                    # GitHub hides the repo from every token of an App that cannot read code.
                    raise FatalError(
                        f"The GitHub App {installation.app_slug} lacks the Contents permission "
                        f"on {repo}. Git cannot clone the repo without it. Give the App the "
                        "Contents permission on GitHub under Developer settings → GitHub Apps "
                        "→ Permissions & events, then accept the change on the installed account."
                    ) from error
            try:
                await ensure()
            except ExecFailed as retry_error:
                logger.warning(
                    "checkout of %s on box %s failed again with a new GitHub token: %s",
                    repo,
                    self.host_id,
                    retry_error,
                )
                raise error from retry_error
            logger.warning(
                "checkout of %s on box %s succeeded with a new GitHub token", repo, self.host_id
            )

    async def prepare(self) -> None:
        await self.clone()
        await self.set_git_identity()

    async def prepare_folder(self) -> None:
        """Also give the folder a new checkout from the one clone of the box, at
        ``commit``. An agent that changes its checkout then moves no other agent's."""
        await super().prepare_folder()
        await checkout.add_worktree(
            self.host,
            repo_path=get_repo_root(self.host.ssh_username),
            target_path=self.repo_path,
            commit=self.commit,
        )

    async def exec(
        self, command: list[str], *, timeout: float, stdin: str = ""
    ) -> subprocess.CompletedProcess[str]:
        if not self.is_ready:
            await self.clone()
        return await self.host.exec(
            command, cwd=self.working_directory, timeout=timeout, stdin=stdin
        )

    async def get_diff(self, *, binary: bool = False) -> str:
        """The checkout's changes since it diverged from the default branch, untracked files
        included. ``binary`` adds the content of changed binary files, so that ``git apply``
        can apply the diff to another checkout."""
        flags = "--binary " if binary else ""
        # A scratch index keeps the agent's own index as it is.
        script = (
            'index=$(mktemp) && cp "$(git rev-parse --git-path index)" "$index" && '
            'GIT_INDEX_FILE="$index" git add --intent-to-add --all && '
            f'GIT_INDEX_FILE="$index" git diff {flags}"$(git merge-base HEAD origin/HEAD)"; '
            'status=$?; rm -f "$index"; exit $status'
        )
        result = await self.host.exec(["sh", "-c", script], cwd=self.repo_path, timeout=60.0)
        if result.returncode:
            raise ExecFailed(
                f"failed to read the workspace diff: "
                f"exit={result.returncode} stderr={result.stderr.strip()}",
                exit_code=result.returncode,
            )
        return result.stdout

    async def set_git_identity(self) -> None:
        """Make the operator's bot user the author of the repo's commits. A
        prepare-commit-msg hook credits the GitHub user of the dispatcher's first sign-in.
        Druks writes both again when it prepares the box. A reused warm host then follows the
        dispatcher of the current run. A system dispatch, or a dispatcher with no GitHub
        sign-in, gets no hook and credits nobody."""
        author = await self.github.get_bot_git_author()
        dispatcher = None
        if account := await Account.get_current(db_session()):
            sign_ins = await Github.list_for_account(account)
            if sign_ins:
                dispatcher = Github.get_user_git_author(sign_ins[0])
        await checkout.set_git_identity(self.host, author, dispatcher, repo_path=self.repo_path)
