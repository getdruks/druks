import asyncio
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, call

import pytest
from conftest import connect_service
from druks import workspaces as workspace_mod
from druks.contrib.software_factory.services import GithubReviewer
from druks.db import db_session
from druks.durable.exceptions import FatalError
from druks.exceptions import SessionNotBoundError
from druks.harnesses.claude import ClaudeHarness
from druks.manifests.steps import PinnedWorkspace
from druks.sandbox import SandboxSecret
from druks.sandbox import repo as checkout
from druks.sandbox.exceptions import ExecFailed
from druks.sandbox.layout import get_repo_root, get_work_root
from druks.secrets.models import VaultSecret
from druks.services.github import Github
from druks.services.github.client import GitHubAppClient
from druks.workflows import current_workflow
from druks.workspaces import RepoWorkspace, Workspace
from githubkit.utils import UNSET
from githubkit_schemas.latest.models import AppPermissions

_CONFIG = SimpleNamespace(
    harness_class=ClaudeHarness,
    model="anthropic/claude-opus-4-8",
    fast_mode=False,
    effort=None,
    timeout=60,
    identity={},
    include_apps=False,
)


class _RecordingHost:
    id = "h1"
    ssh_username = "exedev"
    agent_folder = ""
    work_root = "/home/exedev/work"

    def __init__(self) -> None:
        self.events: list[tuple] = []


async def test_every_agent_call_gets_the_workspace_env(druks_db):
    class DeployWorkspace(Workspace):
        def get_env(self) -> dict[str, str]:
            return {"DEPLOY_TOKEN": "token"}

    calls: list[dict] = []

    class _Host:
        async def run_agent(self, harness, manifest, **kwargs) -> str:
            calls.append(kwargs)
            return "result"

    workspace = DeployWorkspace(None)
    workspace.host = _Host()  # type: ignore[assignment]
    await workspace.run_agent(
        harness=None,
        manifest=None,
        timeout=_CONFIG.timeout,
        identity=_CONFIG.identity,
        include_apps=_CONFIG.include_apps,
        prompt="p",
    )

    assert calls == [
        {
            "extra_env": {"DEPLOY_TOKEN": "token"},
            "prompt": "p",
            "timeout": 60,
            "identity": {},
            "include_apps": False,
        }
    ]


async def test_workspace_exec_makes_the_work_root_and_gives_the_command_its_stdin_there():
    host = SimpleNamespace(
        ssh_username="exedev", agent_folder="", work_root="/home/exedev/work", exec=AsyncMock()
    )
    workspace = Workspace(None)
    workspace.host = host  # type: ignore[assignment]

    await workspace.exec(["python3", "tally.py"], timeout=5, stdin='{"rows": []}')

    work_root = get_work_root("exedev")
    assert host.exec.await_args_list == [
        call(["mkdir", "-p", work_root], timeout=10.0),
        call(["python3", "tally.py"], cwd=work_root, timeout=5, stdin='{"rows": []}'),
    ]


async def test_repo_workspace_prepares_the_clone_and_the_identity(
    monkeypatch: pytest.MonkeyPatch,
):
    host = _RecordingHost()
    subject = SimpleNamespace(repo="acme/widgets", ref="feature")
    workspace = RepoWorkspace(subject)
    workspace.host = host  # type: ignore[assignment]

    async def _ensure(
        _host, *, repo_url: str, ref: str | None, target_path: str, commit: None
    ) -> None:
        host.events.append(("clone", repo_url, ref, target_path))

    async def _git_identity(self: RepoWorkspace) -> None:
        host.events.append(("git_identity",))

    monkeypatch.setattr(workspace_mod.checkout, "ensure", _ensure)
    monkeypatch.setattr(RepoWorkspace, "set_git_identity", _git_identity)

    await workspace.prepare()
    assert host.events == [
        ("clone", "https://github.com/acme/widgets", "feature", get_repo_root("exedev")),
        ("git_identity",),
    ]


async def test_repo_workspace_exec_leaves_the_checkout_of_a_ready_box_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
):
    ensure = AsyncMock()
    monkeypatch.setattr(workspace_mod.checkout, "ensure", ensure)
    host = SimpleNamespace(
        ssh_username="exedev", agent_folder="", work_root="/home/exedev/work", exec=AsyncMock()
    )
    workspace = RepoWorkspace(SimpleNamespace(repo="acme/widgets", ref="feature"))
    workspace.host = host  # type: ignore[assignment]

    await workspace.exec(["make", "test"], timeout=5)
    ensure.assert_awaited_once()

    workspace.is_ready = True
    await workspace.exec(["make", "test"], timeout=5)
    ensure.assert_awaited_once()


async def test_repo_workspace_diff_holds_commits_edits_and_untracked_files(tmp_path: Path):
    def git(*args: str, cwd: Path = tmp_path) -> str:
        identity = ("-c", "user.name=dev", "-c", "user.email=dev@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout

    git("init", "-q", "-b", "main", "origin")
    (tmp_path / "origin" / "kept.txt").write_text("kept\n")
    git("add", "kept.txt", cwd=tmp_path / "origin")
    git("commit", "-q", "-m", "start", cwd=tmp_path / "origin")
    git("clone", "-q", "origin", "checkout")
    checkout = tmp_path / "checkout"
    git("checkout", "-q", "-b", "feature", cwd=checkout)
    (checkout / "committed.txt").write_text("committed\n")
    git("add", "committed.txt", cwd=checkout)
    git("commit", "-q", "-m", "change", cwd=checkout)
    (checkout / "kept.txt").write_text("edited\n")
    (checkout / "untracked.txt").write_text("untracked\n")

    class _CheckoutHost:
        ssh_username = "exedev"
        agent_folder = ""
        work_root = "/home/exedev/work"

        async def exec(
            self, command: list[str], *, cwd: str = "", timeout: float = 30.0
        ) -> subprocess.CompletedProcess[str]:
            assert cwd == get_repo_root(self.ssh_username)
            return subprocess.run(command, cwd=checkout, capture_output=True, text=True)

    workspace = RepoWorkspace(None)
    workspace.host = _CheckoutHost()  # type: ignore[assignment]
    diff = await workspace.get_diff()

    for path in ("committed.txt", "kept.txt", "untracked.txt"):
        assert f"+++ b/{path}" in diff
    assert "?? untracked.txt" in git("status", "--short", cwd=checkout)


async def test_repo_workspace_diff_carries_a_binary_file_only_when_asked(tmp_path: Path):
    def git(*args: str, cwd: Path = tmp_path, stdin: str | None = None) -> str:
        identity = ("-c", "user.name=dev", "-c", "user.email=dev@example.com")
        return subprocess.run(
            ["git", *identity, *args],
            cwd=cwd,
            input=stdin,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    git("init", "-q", "-b", "main", "origin")
    (tmp_path / "origin" / "kept.txt").write_text("kept\n")
    git("add", "kept.txt", cwd=tmp_path / "origin")
    git("commit", "-q", "-m", "start", cwd=tmp_path / "origin")
    git("clone", "-q", "origin", "checkout")
    git("clone", "-q", "origin", "elsewhere")
    checkout = tmp_path / "checkout"
    (checkout / "logo.bin").write_bytes(bytes(range(256)) * 8)

    class _CheckoutHost:
        ssh_username = "exedev"
        agent_folder = ""
        work_root = "/home/exedev/work"

        async def exec(
            self, command: list[str], *, cwd: str = "", timeout: float = 30.0
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.run(command, cwd=checkout, capture_output=True, text=True)

    workspace = RepoWorkspace(None)
    workspace.host = _CheckoutHost()  # type: ignore[assignment]

    assert "GIT binary patch" not in await workspace.get_diff()
    git("apply", "-", cwd=tmp_path / "elsewhere", stdin=await workspace.get_diff(binary=True))
    assert (tmp_path / "elsewhere" / "logo.bin").read_bytes() == (
        checkout / "logo.bin"
    ).read_bytes()


async def _connect(slug: str = "github") -> VaultSecret:
    return await connect_service(
        slug, identity={"app_id": "1", "slug": "druks-operator"}, secrets={"private_key": "pem"}
    )


async def test_repo_workspace_names_its_github_secret_and_repo_before_the_box_exists(druks_db):
    row = await _connect()
    subject = SimpleNamespace(repo="acme/widgets")

    [secret] = await RepoWorkspace.get_secrets(subject)

    assert secret == SandboxSecret(
        name="github",
        secret_id=row.id,
        resources=("acme/widgets",),
        host="github.com",
        access="read",
    )
    assert await Workspace.get_secrets(subject) == []


async def test_a_workspace_selects_its_github_identity_by_service(druks_db):
    row = await _connect("github_reviewer")

    class Reviewing(RepoWorkspace):
        github = GithubReviewer

    [secret] = await Reviewing.get_secrets(SimpleNamespace(repo="o/r"))

    assert (secret.secret_id, secret.resources) == (row.id, ("o/r",))


async def test_a_repo_workspace_only_reads_unless_it_names_write(druks_db, monkeypatch):
    expiry = datetime.now(UTC) + timedelta(hours=1)
    row = await _connect()
    subject = SimpleNamespace(repo="acme/widgets")
    installation = SimpleNamespace(
        id=7, permissions=AppPermissions(contents="write", checks="write", workflows="write")
    )
    minted = SimpleNamespace(token="ghs_operator", expires_at=expiry)
    mint = AsyncMock(return_value=SimpleNamespace(parsed_data=minted))
    apps = SimpleNamespace(
        async_get_repo_installation=AsyncMock(
            return_value=SimpleNamespace(parsed_data=installation)
        ),
        async_create_installation_access_token=mint,
    )
    monkeypatch.setattr(
        "druks.services.github.client.GitHub",
        lambda *args, **kwargs: SimpleNamespace(rest=SimpleNamespace(apps=apps)),
    )

    [reader] = await RepoWorkspace.get_secrets(subject)
    monkeypatch.setattr(RepoWorkspace, "github_access", "write")
    [writer] = await RepoWorkspace.get_secrets(subject)
    for secret in (reader, writer):
        issued = await row.issue_token(secret.resources, access=secret.access)
        assert issued == (minted.token, expiry)

    assert mint.await_args_list == [
        call(7, repositories=["widgets"], permissions={"contents": "read", "checks": "read"}),
        call(7, repositories=["widgets"], permissions=UNSET),
    ]


def _mint_tokens(monkeypatch: pytest.MonkeyPatch, *, contents: str = "write") -> list[str]:
    minted: list[str] = []

    async def get_installation(self, owner_or_repo: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=7,
            app_slug="druks-operator",
            permissions=AppPermissions(contents=contents) if contents else AppPermissions(),
        )

    async def create_installation_token(
        self, installation_id, repositories=(), *, permissions=None
    ):
        minted.append(f"ghs_{len(minted)}")
        return minted[-1], datetime.now(UTC) + timedelta(hours=1)

    monkeypatch.setattr(GitHubAppClient, "get_installation", get_installation)
    monkeypatch.setattr(GitHubAppClient, "create_installation_token", create_installation_token)
    return minted


def _refuse_checkouts(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    """Each checkout fails with the next answer; an empty answer succeeds."""
    asked: list[str] = []

    async def _ensure(
        _host, *, repo_url: str, ref: str | None, target_path: str, commit: None
    ) -> None:
        asked.append(repo_url)
        if answer := answers[len(asked) - 1]:
            raise ExecFailed(f"git clone {repo_url} failed: {answer}", exit_code=128)

    monkeypatch.setattr(workspace_mod.checkout, "ensure", _ensure)
    return asked


def _raise_session_not_bound() -> None:
    raise SessionNotBoundError


def _record_refreshes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    refreshed: list[str] = []

    async def request_refreshes(session, secret_id: str, *, except_host_id: str = "") -> None:
        refreshed.append(secret_id)

    monkeypatch.setattr(workspace_mod.sandbox_client, "request_refreshes", request_refreshes)
    return refreshed


async def test_a_refused_checkout_retries_once_with_a_new_github_token(
    druks_db, monkeypatch: pytest.MonkeyPatch
):
    minted = _mint_tokens(monkeypatch)
    row = await _connect()
    assert await Github.issue_token(("acme/widgets",)) == (minted[0], ANY)
    asked = _refuse_checkouts(monkeypatch, "remote: Repository not found.", "")
    refreshed = _record_refreshes(monkeypatch)
    workspace = RepoWorkspace(SimpleNamespace(repo="acme/widgets", ref=None))
    workspace.host = _RecordingHost()  # type: ignore[assignment]

    # prepare() runs on a task of its own with no session bound, so a read there raises.
    monkeypatch.setattr(db_session.registry, "createfunc", _raise_session_not_bound)
    await asyncio.create_task(workspace.clone())

    assert len(asked) == 2
    assert refreshed == [row.id]
    # The kept token is gone, so the box's next fetch mints a new one.
    assert await Github.issue_token(("acme/widgets",)) == (minted[1], ANY)


async def test_a_checkout_refused_again_raises_the_first_failure(
    druks_db, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    _mint_tokens(monkeypatch)
    await _connect()
    asked = _refuse_checkouts(monkeypatch, "remote: Repository not found.", "second failure")
    _record_refreshes(monkeypatch)
    workspace = RepoWorkspace(SimpleNamespace(repo="acme/widgets", ref=None))
    workspace.host = _RecordingHost()  # type: ignore[assignment]

    with (
        caplog.at_level("WARNING", logger="druks.workspaces"),
        pytest.raises(ExecFailed, match="Repository not found") as raised,
    ):
        await workspace.clone()

    assert len(asked) == 2
    assert "second failure" in str(raised.value.__cause__)
    assert "second failure" in caplog.text


async def test_a_checkout_refused_to_an_app_without_contents_names_the_permission(
    druks_db, monkeypatch: pytest.MonkeyPatch
):
    _mint_tokens(monkeypatch, contents="")
    await _connect()
    asked = _refuse_checkouts(monkeypatch, "remote: Repository not found.")
    workspace = RepoWorkspace(SimpleNamespace(repo="acme/widgets", ref=None))
    workspace.host = _RecordingHost()  # type: ignore[assignment]

    with pytest.raises(FatalError, match="druks-operator lacks the Contents permission"):
        await workspace.clone()

    assert len(asked) == 1


class _LocalHost:
    """A box that runs each command here, where git reads ``https://github.com/acme/site``
    from the folder ``origin``."""

    ssh_username = "exedev"
    agent_folder = ""
    work_root = "/home/exedev/work"

    def __init__(self, origin: Path, root: Path) -> None:
        self.root = root
        self.env = {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{origin}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/acme/site",
        }

    async def exec(
        self, command: list[str], *, cwd: str = "", timeout: float = 30.0
    ) -> subprocess.CompletedProcess[str]:
        home = str(self.root)
        command = [part.replace("/home/exedev", home) for part in command]
        return subprocess.run(command, capture_output=True, text=True, env=self.env)


def _origin(tmp_path: Path) -> tuple[Path, list[str]]:
    """A repository with two commits on ``main``, and the sha of each."""
    origin = tmp_path / "origin"
    identity = ("-c", "user.name=dev", "-c", "user.email=dev@example.com")
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    shas = []
    for text in ("first", "second"):
        (origin / "notes.txt").write_text(text)
        subprocess.run(["git", "-C", str(origin), "add", "notes.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(origin), *identity, "commit", "-q", "-m", text], check=True
        )
        shas.append(
            subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
    return origin, shas


async def test_a_clone_at_a_commit_moves_the_default_branch_there(tmp_path: Path):
    origin, (first, _) = _origin(tmp_path)
    host = _LocalHost(origin, tmp_path / "box")

    await checkout.clone(
        host,  # type: ignore[arg-type]
        repo_url="https://github.com/acme/site",
        ref=None,
        commit=first,
    )

    clone = tmp_path / "box" / get_repo_root("exedev").removeprefix("/home/exedev/")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(clone), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    assert (git("branch", "--show-current"), git("rev-parse", "HEAD")) == ("main", first)
    assert git("branch", "--format=%(refname:short)") == "main"
    assert (clone / "notes.txt").read_text() == "first"


async def test_each_agent_of_a_shared_box_gets_a_new_checkout_of_the_one_clone_at_its_commit(
    tmp_path: Path,
):
    origin, (first, second) = _origin(tmp_path)
    work = tmp_path / "box" / "work"
    hosts = []
    # The clone is at the second commit, and each agent has the commit of its run.
    for folder, commit in (("", second), ("one", first), ("two", second)):
        run = SimpleNamespace(
            pin={"repo": "acme/site", "commit": commit, "covered": False}, github_sign_in=None
        )
        token = current_workflow.set(run)  # type: ignore[arg-type]
        workspace = PinnedWorkspace(None)
        hosts.append(_LocalHost(origin, tmp_path / "box"))
        hosts[-1].agent_folder = folder
        hosts[-1].work_root = get_work_root("exedev", folder)
        workspace.host = hosts[-1]  # type: ignore[assignment]
        try:
            if folder:
                await workspace.prepare_folder()
                # The agent leaves a file, and changes its checkout.
                (work / "agents" / folder / "notes.md").write_text("draft")
                (work / "agents" / folder / "repo" / "notes.txt").write_text("changed")
                await workspace.prepare_folder()
            else:
                await workspace.clone()
        finally:
            current_workflow.reset(token)
        if folder:
            assert workspace.repo_path == f"/home/exedev/work/agents/{folder}/repo"

    def git(folder: str, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(work / "agents" / folder / "repo"), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    # The second call of an agent finds no file and no change of the first call.
    assert [git(folder, "rev-parse", "HEAD") for folder in ("one", "two")] == [first, second]
    assert [git(folder, "branch", "--show-current") for folder in ("one", "two")] == ["", ""]
    assert (work / "agents" / "one" / "repo" / "notes.txt").read_text() == "first"
    assert not (work / "agents" / "one" / "notes.md").exists()
    assert (work / "repo" / "notes.txt").read_text() == "second"


async def test_only_a_commit_that_the_repository_lost_ends_a_step_of_a_shared_box_for_good(
    tmp_path: Path,
):
    origin, (_, second) = _origin(tmp_path)
    host = _LocalHost(origin, tmp_path / "box")
    workspaces = []
    # The box has its clone. The agent has a commit that the clone does not hold.
    for commit in (second, "0" * 40):
        run = SimpleNamespace(
            pin={"repo": "acme/site", "commit": commit, "covered": False}, github_sign_in=None
        )
        token = current_workflow.set(run)  # type: ignore[arg-type]
        workspaces.append(PinnedWorkspace(None))
        current_workflow.reset(token)
        workspaces[-1].host = host  # type: ignore[assignment]
    await workspaces[0].clone()
    host.agent_folder = "one"
    host.work_root = get_work_root("exedev", "one")

    with pytest.raises(FatalError, match="is no longer in the repository 'acme/site'"):
        await workspaces[1].prepare_folder()

    # The repository does not answer. Druks can try the step again.
    origin.rename(tmp_path / "moved")
    with pytest.raises(ExecFailed, match="git fetch of the commit"):
        await workspaces[1].prepare_folder()


async def test_a_pinned_commit_that_is_gone_fails_the_step_in_plain_words(tmp_path: Path):
    origin, _ = _origin(tmp_path)
    run = SimpleNamespace(
        pin={"repo": "acme/site", "commit": "0" * 40, "covered": False}, github_sign_in=None
    )
    token = current_workflow.set(run)  # type: ignore[arg-type]
    workspace = PinnedWorkspace(None)
    workspace.host = _LocalHost(origin, tmp_path / "box")  # type: ignore[assignment]

    try:
        with pytest.raises(FatalError) as raised:
            await workspace.clone()
    finally:
        current_workflow.reset(token)

    assert str(raised.value) == (
        f"The commit {'0' * 40} that the workflow uses is no longer in the repository "
        "'acme/site', for example after a force push. Start the workflow again."
    )
