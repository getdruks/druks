import os
import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, call

import druks.services.github.client as github_api
import pytest
from conftest import connect_service
from druks.accounts.models import Account
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, ServiceNotConnectedError
from druks.services.github import Github, GithubApp
from druks.services.github.client import GitHubAppClient, GitHubClient
from druks.services.github.exceptions import (
    GitHubAppNotActiveError,
    GitHubAppNotInstalledError,
    GitHubRebaseError,
    GitHubUnavailableError,
)
from githubkit.exception import GraphQLFailed, RequestFailed, RequestTimeout
from githubkit.retry import RETRY_SERVER_ERROR


class _Parsed:
    def model_dump(self) -> dict[str, str]:
        return {"id": "review-1"}


class _Response:
    parsed_data = _Parsed()


class _Pulls:
    def __init__(self) -> None:
        self.create_review_kwargs: dict[str, Any] | None = None

    async def async_create_review(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        **kwargs: Any,
    ) -> _Response:
        self.create_review_kwargs = {
            "owner": owner,
            "repo": repo,
            "pr_number": pr_number,
            **kwargs,
        }
        return _Response()


class _Rest:
    def __init__(self) -> None:
        self.pulls = _Pulls()


class _GitHub:
    def __init__(self) -> None:
        self.rest = _Rest()


class _TestGitHubClient(GitHubClient):
    def __init__(self, github: _GitHub) -> None:
        self._github = github


async def test_create_review_omits_empty_comments() -> None:
    github = _GitHub()
    client = _TestGitHubClient(github)

    await client.create_review(
        "ClawHaven/example",
        7,
        event="APPROVE",
        body="Approved.",
    )

    assert github.rest.pulls.create_review_kwargs == {
        "owner": "ClawHaven",
        "repo": "example",
        "pr_number": 7,
        "event": "APPROVE",
        "body": "Approved.",
    }


async def test_enable_auto_merge_uses_squash_mutation() -> None:
    github = SimpleNamespace(async_graphql=AsyncMock())
    client = _TestGitHubClient(github)

    assert await client.enable_auto_merge("ClawHaven/example", "PR_node")

    query, variables = github.async_graphql.await_args.args
    assert "enablePullRequestAutoMerge" in query
    assert "mergeMethod: SQUASH" in query
    assert variables == {"id": "PR_node"}


class _FakeResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def _make_request_failed(status_code: int) -> RequestFailed:
    exc = RequestFailed.__new__(RequestFailed)
    exc.response = _FakeResponse(status_code)  # type: ignore[assignment]
    return exc


async def test_enable_auto_merge_absorbs_graphql_rejection() -> None:
    error = GraphQLFailed(SimpleNamespace(errors=["rejected"]))  # type: ignore[arg-type]
    client = _TestGitHubClient(SimpleNamespace(async_graphql=AsyncMock(side_effect=error)))

    assert not await client.enable_auto_merge("ClawHaven/example", "PR_node")


async def test_enable_auto_merge_raises_transport_failure() -> None:
    error = _make_request_failed(500)
    client = _TestGitHubClient(SimpleNamespace(async_graphql=AsyncMock(side_effect=error)))

    with pytest.raises(RequestFailed) as raised:
        await client.enable_auto_merge("ClawHaven/example", "PR_node")

    assert raised.value is error


@pytest.mark.parametrize("status_code", [405, 409])
async def test_squash_merge_pull_request_absorbs_not_mergeable_status(
    status_code: int,
) -> None:
    pulls = SimpleNamespace(async_merge=AsyncMock(side_effect=_make_request_failed(status_code)))
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(pulls=pulls)))

    assert not await client.squash_merge_pull_request("ClawHaven/example", 7)


async def test_squash_merge_pull_request_raises_other_failures() -> None:
    error = _make_request_failed(422)
    pulls = SimpleNamespace(async_merge=AsyncMock(side_effect=error))
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(pulls=pulls)))

    with pytest.raises(RequestFailed) as raised:
        await client.squash_merge_pull_request("ClawHaven/example", 7)

    assert raised.value is error


async def test_update_pull_request_branch_accepts_already_current_branch() -> None:
    pulls = SimpleNamespace(
        async_update_branch=AsyncMock(side_effect=_make_request_failed(422)),
    )
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(pulls=pulls)))

    await client.update_pull_request_branch("ClawHaven/example", 7)

    pulls.async_update_branch.assert_awaited_once_with("ClawHaven", "example", 7)


async def test_update_pull_request_branch_raises_other_failures() -> None:
    error = _make_request_failed(409)
    pulls = SimpleNamespace(async_update_branch=AsyncMock(side_effect=error))
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(pulls=pulls)))

    with pytest.raises(RequestFailed) as raised:
        await client.update_pull_request_branch("ClawHaven/example", 7)

    assert raised.value is error


async def test_create_branch_starts_at_the_head_of_the_default_branch() -> None:
    repository = SimpleNamespace(parsed_data=SimpleNamespace(default_branch="trunk"))
    head = SimpleNamespace(parsed_data=SimpleNamespace(object_=SimpleNamespace(sha="abc123")))
    git = SimpleNamespace(async_get_ref=AsyncMock(return_value=head), async_create_ref=AsyncMock())
    repos = SimpleNamespace(async_get=AsyncMock(return_value=repository))
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(repos=repos, git=git)))

    await client.create_branch("ClawHaven/example", "agent/ACME-5")

    git.async_get_ref.assert_awaited_once_with("ClawHaven", "example", "heads/trunk")
    git.async_create_ref.assert_awaited_once_with(
        "ClawHaven", "example", ref="refs/heads/agent/ACME-5", sha="abc123"
    )


async def test_create_branch_starts_at_the_head_of_a_given_base_and_returns_it() -> None:
    head = SimpleNamespace(parsed_data=SimpleNamespace(object_=SimpleNamespace(sha="def456")))
    git = SimpleNamespace(async_get_ref=AsyncMock(return_value=head), async_create_ref=AsyncMock())
    repos = SimpleNamespace(async_get=AsyncMock())
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(repos=repos, git=git)))

    tip = await client.create_branch("ClawHaven/example", "agent/ACME-6", base="agent/ACME-5")

    assert tip == "def456"
    repos.async_get.assert_not_awaited()
    git.async_get_ref.assert_awaited_once_with("ClawHaven", "example", "heads/agent/ACME-5")
    git.async_create_ref.assert_awaited_once_with(
        "ClawHaven", "example", ref="refs/heads/agent/ACME-6", sha="def456"
    )


async def test_a_pull_request_takes_another_base() -> None:
    pulls = SimpleNamespace(async_update=AsyncMock())
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(pulls=pulls)))

    await client.update_pull_request_base("ClawHaven/example", 9, base="trunk")

    pulls.async_update.assert_awaited_once_with("ClawHaven", "example", 9, base="trunk")


def _rebasing_client(
    *, behind_onto: int = 2, behind_since: int = 0, merge_error: Exception | None = None
):
    """A client whose branch is ``behind_onto`` commits behind the tip that it moves onto,
    and ``behind_since`` commits behind ``old-base``, the commit that the caller names."""

    def ref(sha: str):
        return SimpleNamespace(parsed_data=SimpleNamespace(object_=SimpleNamespace(sha=sha)))

    author = SimpleNamespace(
        name="Druks Agent", email="agent@druks.ai", date="2026-11-24T10:00:00Z"
    )

    def commit(message: str = "", tree: str = "", sha: str = ""):
        return SimpleNamespace(
            parsed_data=SimpleNamespace(
                message=message, tree=SimpleNamespace(sha=tree), sha=sha, author=author
            )
        )

    def compare(owner, name, *, basehead):
        behind_by = behind_since if basehead.startswith("old-base...") else behind_onto
        return SimpleNamespace(parsed_data=SimpleNamespace(behind_by=behind_by))

    git = SimpleNamespace(
        async_get_ref=AsyncMock(side_effect=lambda owner, name, path: ref(path + "-sha")),
        async_get_commit=AsyncMock(
            side_effect=lambda owner, name, sha: commit(message="Build it", tree=f"tree-of-{sha}")
        ),
        async_create_ref=AsyncMock(),
        async_create_commit=AsyncMock(
            side_effect=lambda owner, name, **kwargs: commit(
                sha=f"commit-{len(kwargs['parents'])}-{kwargs['parents'][0]}"
            )
        ),
        async_update_ref=AsyncMock(),
        async_delete_ref=AsyncMock(),
    )
    merge = SimpleNamespace(
        parsed_data=SimpleNamespace(commit=SimpleNamespace(tree=SimpleNamespace(sha="merged-tree")))
    )
    repos = SimpleNamespace(
        async_merge=AsyncMock(return_value=merge, side_effect=merge_error),
        async_compare_commits=AsyncMock(side_effect=compare),
    )
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(git=git, repos=repos)))
    return client, git, repos


async def test_a_branch_moves_onto_the_new_tip_with_the_merge_starting_from_its_old_base() -> None:
    """A plain merge of the new tip starts from the branch's own copy of the commits below it,
    and conflicts when one of them was amended or squashed. The merge starts from the old
    base instead: a commit there with the new tip's tree, and the branch merged into it."""
    client, git, repos = _rebasing_client()

    tip = await client.rebase_branch(
        "ClawHaven/example", "agent/ACME-2", onto="agent/ACME-1", since="old-base"
    )

    assert tip == "heads/agent/ACME-1-sha"
    git.async_create_commit.assert_any_await(
        "ClawHaven",
        "example",
        message="Base of agent/ACME-2",
        tree="tree-of-heads/agent/ACME-1-sha",
        parents=["old-base"],
    )
    [scratch_call] = git.async_create_ref.await_args_list
    scratch = scratch_call.kwargs["ref"].removeprefix("refs/heads/")
    assert scratch.startswith("agent/ACME-2-rebase-")
    assert scratch_call.kwargs["sha"] == "commit-1-old-base"
    repos.async_merge.assert_awaited_once_with(
        "ClawHaven", "example", base=scratch, head="heads/agent/ACME-2-sha"
    )
    git.async_create_commit.assert_any_await(
        "ClawHaven",
        "example",
        message="Build it",
        tree="merged-tree",
        parents=["heads/agent/ACME-1-sha"],
        author={"name": "Druks Agent", "email": "agent@druks.ai", "date": "2026-11-24T10:00:00Z"},
    )
    git.async_update_ref.assert_awaited_once_with(
        "ClawHaven",
        "example",
        "heads/agent/ACME-2",
        sha="commit-1-heads/agent/ACME-1-sha",
        force=True,
    )
    git.async_delete_ref.assert_awaited_once_with("ClawHaven", "example", f"heads/{scratch}")


async def test_a_branch_that_holds_the_new_tip_already_is_left_alone() -> None:
    client, git, repos = _rebasing_client(behind_onto=0)

    tip = await client.rebase_branch(
        "ClawHaven/example", "agent/ACME-2", onto="agent/ACME-1", since="old-base"
    )

    assert tip == "heads/agent/ACME-1-sha"
    repos.async_merge.assert_not_awaited()
    git.async_create_ref.assert_not_awaited()
    git.async_update_ref.assert_not_awaited()


async def test_a_branch_that_does_not_sit_on_the_named_commit_is_refused_and_not_moved() -> None:
    """A merge from a commit that the branch does not hold takes the changes of others as the
    branch's own."""
    client, git, repos = _rebasing_client(behind_since=1)

    with pytest.raises(GitHubRebaseError, match="agent/ACME-2 does not sit on old-bas"):
        await client.rebase_branch(
            "ClawHaven/example", "agent/ACME-2", onto="agent/ACME-1", since="old-base"
        )

    git.async_create_ref.assert_not_awaited()
    git.async_update_ref.assert_not_awaited()


async def test_a_real_conflict_raises_moves_nothing_and_removes_the_scratch_branch() -> None:
    client, git, _ = _rebasing_client(merge_error=_make_request_failed(409))

    with pytest.raises(GitHubRebaseError, match="agent/ACME-2 conflicts with agent/ACME-1"):
        await client.rebase_branch(
            "ClawHaven/example", "agent/ACME-2", onto="agent/ACME-1", since="old-base"
        )

    git.async_update_ref.assert_not_awaited()
    git.async_delete_ref.assert_awaited_once()


async def test_a_rebase_raises_other_failures() -> None:
    error = _make_request_failed(404)
    client, _, _ = _rebasing_client(merge_error=error)

    with pytest.raises(RequestFailed) as raised:
        await client.rebase_branch(
            "ClawHaven/example", "agent/ACME-2", onto="agent/ACME-1", since="old-base"
        )

    assert raised.value is error


def _merge_when_ready_client(
    *,
    state: str = "open",
    auto_merge_accepted: bool = True,
    squash_merge_accepted: bool = True,
) -> tuple[_TestGitHubClient, Mock]:
    client = _TestGitHubClient(SimpleNamespace())
    operations = Mock()
    get_pull_request = AsyncMock(return_value={"state": state, "node_id": "PR_node"})
    update_pull_request_branch = AsyncMock()
    enable_auto_merge = AsyncMock(return_value=auto_merge_accepted)
    squash_merge_pull_request = AsyncMock(return_value=squash_merge_accepted)
    operations.attach_mock(get_pull_request, "get_pull_request")
    operations.attach_mock(update_pull_request_branch, "update_pull_request_branch")
    operations.attach_mock(enable_auto_merge, "enable_auto_merge")
    operations.attach_mock(squash_merge_pull_request, "squash_merge_pull_request")
    client.get_pull_request = get_pull_request
    client.update_pull_request_branch = update_pull_request_branch
    client.enable_auto_merge = enable_auto_merge
    client.squash_merge_pull_request = squash_merge_pull_request
    return client, operations


async def test_merge_when_ready_short_circuits_closed_pull_request() -> None:
    client, operations = _merge_when_ready_client(state="closed")

    assert await client.merge_when_ready("ClawHaven/example", 7)
    assert operations.mock_calls == [call.get_pull_request("ClawHaven/example", 7)]


async def test_merge_when_ready_merges_clean_pull_request_directly() -> None:
    client, operations = _merge_when_ready_client()

    assert await client.merge_when_ready("ClawHaven/example", 7)
    assert operations.mock_calls == [
        call.get_pull_request("ClawHaven/example", 7),
        call.squash_merge_pull_request("ClawHaven/example", 7),
    ]


async def test_merge_when_ready_arms_auto_merge_before_updating_branch() -> None:
    client, operations = _merge_when_ready_client(squash_merge_accepted=False)

    assert await client.merge_when_ready("ClawHaven/example", 7)
    assert operations.mock_calls == [
        call.get_pull_request("ClawHaven/example", 7),
        call.squash_merge_pull_request("ClawHaven/example", 7),
        call.enable_auto_merge("ClawHaven/example", "PR_node"),
        call.update_pull_request_branch("ClawHaven/example", 7),
    ]


async def test_merge_when_ready_reports_unsettled_merge() -> None:
    client, operations = _merge_when_ready_client(
        auto_merge_accepted=False,
        squash_merge_accepted=False,
    )

    assert not await client.merge_when_ready("ClawHaven/example", 7)
    assert operations.mock_calls == [
        call.get_pull_request("ClawHaven/example", 7),
        call.squash_merge_pull_request("ClawHaven/example", 7),
        call.enable_auto_merge("ClawHaven/example", "PR_node"),
    ]


class _TestGitHubAppClient(GitHubAppClient):
    def __init__(self, apps: Any) -> None:
        self._slug = "example-app"
        self._app = SimpleNamespace(rest=SimpleNamespace(apps=apps))


async def test_an_account_installation_falls_back_to_the_user_endpoint() -> None:
    apps = SimpleNamespace(
        async_get_org_installation=AsyncMock(side_effect=_make_request_failed(404)),
        async_get_user_installation=AsyncMock(
            return_value=SimpleNamespace(parsed_data=SimpleNamespace(id=42))
        ),
    )

    assert (await _TestGitHubAppClient(apps).get_installation("czpython")).id == 42
    apps.async_get_org_installation.assert_awaited_once_with("czpython")
    apps.async_get_user_installation.assert_awaited_once_with("czpython")


async def test_an_org_installation_does_not_consult_the_user_endpoint() -> None:
    apps = SimpleNamespace(
        async_get_org_installation=AsyncMock(
            return_value=SimpleNamespace(parsed_data=SimpleNamespace(id=41))
        ),
        async_get_user_installation=AsyncMock(),
    )

    assert (await _TestGitHubAppClient(apps).get_installation("clawhaven")).id == 41
    apps.async_get_user_installation.assert_not_awaited()


async def test_installation_lookup_404_names_the_repo() -> None:
    """An App without access to the repo fails at the installation lookup. The raw
    githubkit repr (``Response(404 Not Found, …)``) is what a run's failure column
    would show the operator — translate it into an error that names the repo and
    the fix."""
    apps = SimpleNamespace(
        async_get_repo_installation=AsyncMock(side_effect=_make_request_failed(404))
    )

    with pytest.raises(GitHubAppNotInstalledError) as raised:
        await _TestGitHubAppClient(apps).get_installation("ClawHaven/acme-app")

    assert "The GitHub App example-app has no access to ClawHaven/acme-app" in str(raised.value)
    assert "install the app" in str(raised.value)


async def test_list_repos_paginates() -> None:
    first_page = [
        SimpleNamespace(
            full_name=f"czpython/repo-{number}", description=None, node_id="R", pushed_at=None
        )
        for number in range(100)
    ]
    second_page = [
        SimpleNamespace(
            full_name="czpython/repo-100", description="first", node_id="R", pushed_at=None
        ),
        SimpleNamespace(
            full_name="czpython/repo-101", description="second", node_id="R", pushed_at=None
        ),
    ]
    apps = SimpleNamespace(
        async_list_repos_accessible_to_installation=AsyncMock(
            side_effect=[
                SimpleNamespace(parsed_data=SimpleNamespace(repositories=first_page)),
                SimpleNamespace(parsed_data=SimpleNamespace(repositories=second_page)),
            ]
        )
    )
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(apps=apps)))

    repos = await client.list_repos()

    assert len(repos) == 102
    assert repos[0] == {
        "full_name": "czpython/repo-0",
        "description": None,
        "node_id": "R",
        "pushed_at": "",
    }
    assert repos[-1]["description"] == "second"
    apps.async_list_repos_accessible_to_installation.assert_has_awaits(
        [call(per_page=100, page=1), call(per_page=100, page=2)]
    )


async def test_get_bot_user_id_asks_with_an_active_installation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    users = SimpleNamespace(
        async_get_by_username=AsyncMock(
            return_value=SimpleNamespace(parsed_data=SimpleNamespace(id=123456789))
        )
    )
    tokens = []

    @asynccontextmanager
    async def github(auth, *, base_url, **_):
        tokens.append(auth.token)
        yield SimpleNamespace(rest=SimpleNamespace(users=users))

    monkeypatch.setattr(github_api, "GitHub", github)
    installations = [
        SimpleNamespace(id=1, suspended_at="2026-11-01T00:00:00Z"),
        SimpleNamespace(id=2, suspended_at=None),
    ]
    apps = SimpleNamespace(
        async_list_installations=AsyncMock(return_value=SimpleNamespace(parsed_data=installations))
    )
    client = _TestGitHubAppClient(apps)
    client.create_installation_token = AsyncMock(return_value=("ghs_two", None))

    assert await client.get_bot_user_id() == 123456789
    # A suspended installation mints no token.
    client.create_installation_token.assert_awaited_once_with(2)
    assert tokens == ["ghs_two"]
    users.async_get_by_username.assert_awaited_once_with("example-app[bot]")


async def test_get_bot_user_id_without_an_active_installation_says_so() -> None:
    installations = [SimpleNamespace(id=1, suspended_at="2026-11-01T00:00:00Z")]
    apps = SimpleNamespace(
        async_list_installations=AsyncMock(return_value=SimpleNamespace(parsed_data=installations))
    )

    with pytest.raises(GitHubAppNotActiveError, match="no active installation"):
        await _TestGitHubAppClient(apps).get_bot_user_id()


async def test_the_app_lists_the_accounts_of_its_installations_that_are_not_suspended() -> None:
    installations = [
        SimpleNamespace(account=SimpleNamespace(login="acme"), suspended_at=None),
        SimpleNamespace(account=SimpleNamespace(login="globex"), suspended_at="2026-12-01"),
    ]
    apps = SimpleNamespace(
        async_list_installations=AsyncMock(return_value=SimpleNamespace(parsed_data=installations))
    )
    client = _TestGitHubAppClient(apps)
    client._app_id = "suspended-test"

    assert await client.list_installation_accounts(cached=False) == ("acme", "globex")
    assert await client.list_installation_accounts(is_suspended_listed=False) == ("acme",)


async def test_the_app_row_keeps_the_bot_user_id(druks_db, monkeypatch: pytest.MonkeyPatch):
    row = await connect_service(
        "github", identity={"app_id": "1", "slug": "druks-acme"}, secrets={"private_key": "pem"}
    )
    app = SimpleNamespace(get_bot_user_id=AsyncMock(return_value=7))
    monkeypatch.setattr(Github, "_app_client", staticmethod(lambda row: app))

    author = await Github.get_bot_git_author()

    assert author == ("druks-acme[bot]", "7+druks-acme[bot]@users.noreply.github.com")
    assert row.identity["bot_user_id"] == 7
    assert await Github.get_bot_git_author() == author
    app.get_bot_user_id.assert_awaited_once()


async def test_the_app_row_makes_the_bot_the_author_and_a_sign_in_after_it_credits_its_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    env = {**os.environ, "HOME": str(tmp_path), "GIT_CONFIG_GLOBAL": str(tmp_path / ".gitconfig")}

    async def exec(command, *, timeout):
        result = subprocess.run(command, env=env, check=False, capture_output=True, text=True)
        return SimpleNamespace(returncode=result.returncode, stderr=result.stderr)

    def commit_message(repo_name: str) -> str:
        # The agent clones its repos after Druks writes the identity.
        repo = tmp_path / repo_name
        subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True)
        message = tmp_path / f"{repo_name}.msg"
        message.write_text("Change\n")
        hook = repo / ".git" / "hooks" / "prepare-commit-msg"
        if hook.exists():
            subprocess.run([str(hook), str(message)], cwd=repo, env=env, check=True)
        return message.read_text()

    # Each GitHub App prepares the box, the review App too.
    monkeypatch.setattr(
        GithubApp,
        "get_bot_git_author",
        AsyncMock(return_value=("app[bot]", "1+app[bot]@users.noreply.github.com")),
    )
    host = SimpleNamespace(id="sandbox-1", exec=exec)
    app_row = SimpleNamespace(id="app-1", account_id=None, identity={"slug": "app"})
    sign_in = SimpleNamespace(
        id="sign-in-1",
        account_id="account-1",
        identity={"authority": "https://github.com", "subject": "42", "login": "octocat"},
    )

    await GithubApp.prepare_sandbox(host, Connection(GithubApp, app_row))  # type: ignore[arg-type]
    email = subprocess.run(
        ["git", "config", "--global", "user.email"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert email.stdout.strip() == "1+app[bot]@users.noreply.github.com"
    assert commit_message("first") == "Change\n"
    assert (tmp_path / "first" / ".git" / "info" / "exclude").exists()

    await GithubApp.prepare_sandbox(host, Connection(GithubApp, sign_in))  # type: ignore[arg-type]
    assert "Co-Authored-By: octocat <42+octocat@users.noreply.github.com>" in commit_message(
        "second"
    )


@pytest.mark.parametrize(
    "error",
    [
        ServiceNotConnectedError("github"),
        GitHubAppNotActiveError("druks-acme"),
        TimeoutError(),
        RequestTimeout(Mock()),
    ],
)
async def test_a_failed_bot_lookup_leaves_the_box_without_an_author(
    monkeypatch: pytest.MonkeyPatch, caplog, error
):
    monkeypatch.setattr(Github, "get_bot_git_author", AsyncMock(side_effect=error))
    host = SimpleNamespace(id="sandbox-1", exec=AsyncMock())
    sign_in = SimpleNamespace(id="sign-in-1", identity={"subject": "42", "login": "octocat"})

    await Github.prepare_sandbox(host, Connection(Github, sign_in))  # type: ignore[arg-type]

    host.exec.assert_not_awaited()
    assert "Sandbox sandbox-1 has no bot author" in caplog.text


def _template_generating_client(repo_apis: Any) -> _TestGitHubClient:
    return _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(repos=repo_apis)))


async def test_create_repo_from_template_generates_a_private_repo() -> None:
    repo_apis = SimpleNamespace(async_create_using_template=AsyncMock())
    client = _template_generating_client(repo_apis)

    full_name = await client.create_repo_from_template(
        "clawhaven", "clawhaven/shop-template", "acme-coffee"
    )

    assert full_name == "clawhaven/acme-coffee"
    repo_apis.async_create_using_template.assert_awaited_once_with(
        "clawhaven",
        "shop-template",
        name="acme-coffee",
        owner="clawhaven",
        private=True,
    )


async def test_create_repo_from_template_reads_a_taken_name_as_already_created() -> None:
    repo_apis = SimpleNamespace(
        async_create_using_template=AsyncMock(side_effect=_make_request_failed(422))
    )
    client = _template_generating_client(repo_apis)

    full_name = await client.create_repo_from_template(
        "clawhaven", "clawhaven/shop-template", "acme-coffee"
    )

    assert full_name == "clawhaven/acme-coffee"


class _Checks:
    def __init__(self, posted_ids: tuple[int, ...] = ()) -> None:
        self.posted_ids = posted_ids
        self.calls: list[tuple[str, Any]] = []

    async def async_list_for_ref(self, owner: str, repo: str, ref: str, **kwargs: Any) -> Any:
        runs = [SimpleNamespace(id=run_id) for run_id in self.posted_ids]
        return SimpleNamespace(parsed_data=SimpleNamespace(check_runs=runs))

    async def async_create(self, owner: str, repo: str, *, data: dict[str, Any]) -> Any:
        self.calls.append(("create", data))
        return SimpleNamespace(parsed_data=SimpleNamespace(id=900))

    async def async_update(
        self, owner: str, repo: str, check_run_id: int, *, data: dict[str, Any]
    ) -> Any:
        self.calls.append(("update", {"check_run_id": check_run_id, **data}))


def _checks_client(checks: _Checks) -> _TestGitHubClient:
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(checks=checks)))
    client._app_id = "41"
    return client


async def test_post_check_run_creates_the_run_and_sends_annotations_in_batches() -> None:
    checks = _Checks()

    await _checks_client(checks).post_check_run(
        "acme/widget",
        head_sha="0f3a2c1d",
        name="druks-house-rules",
        status="completed",
        conclusion="failure",
        title="120 findings",
        summary="One annotation per finding.",
        annotations=[{"path": "app.py", "start_line": line} for line in range(120)],
    )

    assert [name for name, _ in checks.calls] == ["create", "update", "update"]
    assert checks.calls[0][1]["head_sha"] == "0f3a2c1d"
    assert checks.calls[0][1]["conclusion"] == "failure"
    assert [len(data["output"]["annotations"]) for _, data in checks.calls] == [50, 50, 20]
    assert {data["check_run_id"] for _, data in checks.calls[1:]} == {900}


async def test_post_check_run_updates_the_run_this_app_already_posted() -> None:
    checks = _Checks(posted_ids=(77,))

    await _checks_client(checks).post_check_run(
        "acme/widget",
        head_sha="0f3a2c1d",
        name="druks-house-rules",
        status="in_progress",
        title="Checking",
        summary="",
    )

    assert checks.calls == [
        (
            "update",
            {
                "check_run_id": 77,
                "name": "druks-house-rules",
                "status": "in_progress",
                "output": {"title": "Checking", "summary": "", "annotations": []},
            },
        )
    ]


def _actions_client(actions: Any) -> _TestGitHubClient:
    return _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(actions=actions)))


async def test_dispatch_workflow_returns_the_run_it_started() -> None:
    dispatched = SimpleNamespace(parsed_data=SimpleNamespace(workflow_run_id=4512))
    actions = SimpleNamespace(async_create_workflow_dispatch=AsyncMock(return_value=dispatched))

    run_id = await _actions_client(actions).dispatch_workflow(
        "acme/portal", "deploy.yml", ref="main", inputs={"environment": "dev"}
    )

    assert run_id == 4512
    actions.async_create_workflow_dispatch.assert_awaited_once_with(
        "acme", "portal", "deploy.yml", ref="main", inputs={"environment": "dev"}
    )


async def test_dispatch_workflow_without_inputs_omits_them() -> None:
    dispatched = SimpleNamespace(parsed_data=SimpleNamespace(workflow_run_id=4512))
    actions = SimpleNamespace(async_create_workflow_dispatch=AsyncMock(return_value=dispatched))

    await _actions_client(actions).dispatch_workflow("acme/portal", "deploy.yml", ref="main")

    actions.async_create_workflow_dispatch.assert_awaited_once_with(
        "acme", "portal", "deploy.yml", ref="main", inputs=github_api.UNSET
    )


async def test_get_workflow_run_reads_its_status_and_conclusion() -> None:
    run = {"status": "completed", "conclusion": "success", "html_url": "https://x/runs/4512"}
    fetched = SimpleNamespace(parsed_data=SimpleNamespace(model_dump=lambda: run))
    actions = SimpleNamespace(async_get_workflow_run=AsyncMock(return_value=fetched))

    assert await _actions_client(actions).get_workflow_run("acme/portal", 4512) == run
    actions.async_get_workflow_run.assert_awaited_once_with("acme", "portal", 4512)


def test_github_clients_wait_with_a_limit() -> None:
    clients = [
        GitHubClient("token", app_id="1", slug="druks")._github,
        GitHubAppClient(app_id="1", private_key="key")._app,
    ]

    assert [client.config.timeout for client in clients] == [github_api.DEFAULT_TIMEOUT] * 2
    assert [client.config.auto_retry for client in clients] == [RETRY_SERVER_ERROR] * 2


async def test_a_persons_token_lists_the_repositories_of_one_installation() -> None:
    repository = SimpleNamespace(
        full_name="acme/api", description=None, node_id="R_api", pushed_at="2026-12-10"
    )
    listing = AsyncMock(
        return_value=SimpleNamespace(parsed_data=SimpleNamespace(repositories=[repository]))
    )
    apps = SimpleNamespace(async_list_installation_repos_for_authenticated_user=listing)
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(apps=apps)))

    [repo] = await client.list_repos(22)

    assert (repo["full_name"], repo["pushed_at"]) == ("acme/api", "2026-12-10")
    listing.assert_awaited_once_with(22, per_page=100, page=1)


async def test_a_listing_with_a_limit_stops_at_the_page_that_reaches_it() -> None:
    page = [
        SimpleNamespace(full_name=f"acme/r{index}", description=None, node_id="R", pushed_at=None)
        for index in range(100)
    ]
    listing = AsyncMock(
        return_value=SimpleNamespace(parsed_data=SimpleNamespace(repositories=page))
    )
    apps = SimpleNamespace(async_list_repos_accessible_to_installation=listing)
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(apps=apps)))

    repos = await client.list_repos(limit=150)

    assert (len(repos), listing.await_count) == (150, 2)


async def test_a_persons_token_skips_the_suspended_installations() -> None:
    installations = [
        SimpleNamespace(id=11, suspended_at=None),
        SimpleNamespace(id=22, suspended_at="x"),
    ]
    listing = AsyncMock(
        return_value=SimpleNamespace(parsed_data=SimpleNamespace(installations=installations))
    )
    apps = SimpleNamespace(async_list_installations_for_authenticated_user=listing)
    client = _TestGitHubClient(SimpleNamespace(rest=SimpleNamespace(apps=apps)))

    assert await client.list_user_installation_ids() == [11]


async def test_the_required_checks_join_the_branch_protection_and_the_rulesets() -> None:
    def ruleset(*contexts: str) -> dict:
        checks = [{"context": context} for context in contexts]
        return {"parameters": {"requiredStatusChecks": checks}}

    nodes = [
        {
            "nameWithOwner": "acme/api",
            "defaultBranchRef": {
                "name": "main",
                "refUpdateRule": {"requiredStatusCheckContexts": ["ci"]},
                "rules": {"nodes": [ruleset("ci", "lint"), {"parameters": {}}]},
            },
        },
        {
            "nameWithOwner": "acme/site",
            "defaultBranchRef": {"name": "trunk", "refUpdateRule": None, "rules": {"nodes": []}},
        },
        {"nameWithOwner": "acme/empty", "defaultBranchRef": None},
    ]
    client = _TestGitHubClient(
        SimpleNamespace(async_graphql=AsyncMock(return_value={"nodes": nodes}))
    )

    required = await client.list_required_checks(["R_1", "R_2", "R_3"])

    assert required == {
        "acme/api": ("main", ["ci", "lint"]),
        "acme/site": ("trunk", []),
        "acme/empty": None,
    }


class _FactsClient:
    """GitHub as one token reads it: the repositories of each installation, by name with
    their push time, and the checks of each. With ``is_unlisted``, GitHub refuses the list
    of the repositories. With ``is_refused``, it refuses the query of the checks."""

    def __init__(
        self,
        repositories: dict[str, str],
        *,
        is_unlisted: bool = False,
        is_refused: bool = False,
    ) -> None:
        self.repositories = repositories
        self.is_unlisted = is_unlisted
        self.is_refused = is_refused
        self.listed = []

    async def list_repos(self, installation_id=0, *, limit=None):
        self.listed.append((installation_id, limit))
        if self.is_unlisted:
            raise _make_request_failed(403)
        repos = [
            {"full_name": name, "node_id": name, "pushed_at": pushed_at}
            for name, pushed_at in self.repositories.items()
        ]
        return repos[:limit]

    async def list_required_checks(self, node_ids):
        if self.is_refused:
            raise GraphQLFailed(SimpleNamespace(errors=["refused"]))  # type: ignore[arg-type]
        return {name: ("main", ["ci"] if name == "acme/api" else []) for name in node_ids}


@pytest.fixture
async def github_card(druks_db):
    return await connect_service(
        "github", identity={"app_id": "1", "slug": "druks"}, secrets={"private_key": "pem"}
    )


def _install(monkeypatch: pytest.MonkeyPatch, clients: dict[str, _FactsClient]) -> None:
    """Install the App on the account of each of ``clients``, and on an account whose
    installation is suspended, which gets no token."""

    async def get_client(owner_or_repo):
        if owner_or_repo == "suspended":
            raise _make_request_failed(403)
        return clients[owner_or_repo]

    async def list_installation_accounts(*, is_suspended_listed=True):
        return (*clients, "suspended") if is_suspended_listed else tuple(clients)

    app = SimpleNamespace(list_installation_accounts=list_installation_accounts)
    monkeypatch.setattr(GithubApp, "_app_client", staticmethod(lambda row: app))
    monkeypatch.setattr(Github, "get_client", get_client)


async def test_the_app_reads_each_installation_with_its_own_token(
    github_card, monkeypatch: pytest.MonkeyPatch
):
    _install(
        monkeypatch,
        {
            "acme": _FactsClient({"acme/api": "2026-12-10", "acme/old": "2025-01-01"}),
            "globex": _FactsClient({"globex/web": "2026-12-15"}),
            "initech": _FactsClient({"initech/app": "2026-12-01"}, is_refused=True),
            "umbrella": _FactsClient({"umbrella/lab": "2026-12-20"}, is_unlisted=True),
        },
    )
    monkeypatch.setattr("druks.services.github.services._REPOSITORIES_READ", 3)

    facts = await Github.get_facts(Connection(Github, github_card))

    # The oldest repository is past the bound, GitHub refused the checks of initech's and
    # the list of umbrella's, and the suspended installation is left out.
    assert list(facts.items()) == [
        ("Installations that Druks could not read", "1"),
        ("Repositories that Druks did not read", "2"),
        ("globex/web", "default branch main; no required checks"),
        ("acme/api", "default branch main; required checks: ci"),
    ]


async def test_a_read_lists_a_bounded_number_of_repositories(
    github_card, monkeypatch: pytest.MonkeyPatch
):
    acme = _FactsClient({"acme/api": "2026-12-10", "acme/site": "2026-12-11", "acme/old": ""})
    globex = _FactsClient({"globex/web": "2026-12-15"})
    _install(monkeypatch, {"acme": acme, "globex": globex})
    monkeypatch.setattr("druks.services.github.services._REPOSITORIES_LISTED", 2)
    monkeypatch.setattr("druks.services.github.services._REPOSITORIES_READ", 1)

    facts = await Github.get_facts(Connection(Github, github_card))

    assert (acme.listed, globex.listed) == ([(0, 2)], [])
    assert facts["Repositories that Druks did not read"] == "1 or more"
    assert list(facts)[-1] == "acme/site"


@pytest.mark.parametrize("refusal", ["is_unlisted", "is_refused"])
async def test_a_read_that_gets_no_checks_fails_so_that_the_old_facts_stay(
    github_card, monkeypatch: pytest.MonkeyPatch, refusal
):
    _install(monkeypatch, {"acme": _FactsClient({"acme/api": "2026-12-10"}, **{refusal: True})})

    with pytest.raises(GitHubUnavailableError):
        await Github.get_facts(Connection(Github, github_card))


async def test_a_sign_in_reads_the_installations_that_the_person_reaches(
    druks_db, github_card, monkeypatch: pytest.MonkeyPatch
):
    person = await Account.get_or_create(druks_db, "person@example.com")
    sign_in = await VaultSecret.connect(
        druks_db, Audience.service("github"), account_id=person.id, refresh_token="rt", scopes=[]
    )
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="ghu-person"))
    client = _FactsClient({"globex/web": "2026-12-15"})
    client.list_user_installation_ids = AsyncMock(return_value=[22])
    tokens = []

    def make_client(token, **identity):
        tokens.append(token)
        return client

    monkeypatch.setattr(github_api, "GitHubClient", make_client)

    facts = await Github.get_facts(Connection(Github, sign_in))

    assert (tokens, client.listed) == (["ghu-person"], [(22, 500)])
    assert list(facts) == ["globex/web"]


FACTS = {
    "acme/api": "default branch main; required checks: ci",
    "acme/site": "default branch main; no required checks",
}


def test_a_narrowed_box_is_told_only_the_repositories_that_its_token_reaches() -> None:
    # The token is minted for the owner of the first repository, so globex/web is not in it.
    # Druks read every repository of the row, so no installation covers acme/unread.
    reached = Github.get_reached_facts(FACTS, ("Acme/Site", "acme/unread", "globex/web"))

    assert reached == {"acme/site": "default branch main; no required checks"}


def test_a_narrowed_box_counts_its_repositories_that_druks_did_not_read() -> None:
    facts = {"Repositories that Druks did not read": "40 or more", **FACTS}

    reached = Github.get_reached_facts(facts, ("acme/site", "acme/unread"))

    assert reached == {
        "Repositories that Druks did not read": "1",
        "acme/site": "default branch main; no required checks",
    }
