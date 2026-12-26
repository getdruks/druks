from druks.exceptions import DruksError


class GitHubAppNotInstalledError(DruksError):
    """The GitHub App has no installation covering the repo — it was never
    installed there, the repo isn't in the installation's selected
    repositories, or the repo doesn't exist. The message names the App and the
    repo so a run failure surfaces the actionable cause, not githubkit's response repr."""

    def __init__(self, repo: str, *, app: str) -> None:
        super().__init__(
            f"The GitHub App {app} has no access to {repo} — install the app on the "
            "repo (or add it to the installation's selected repositories)."
        )
        self.repo = repo
        self.app = app


class RepositoryNotFoundError(DruksError):
    """GitHub finds no repository with the name, through the App and with no token.
    GitHub answers so for a name that does not exist, and for a private repository that
    the App does not cover, so that nobody can test which private repositories exist.
    ``app`` is the slug of the GitHub App of the installation, empty when it has none."""

    def __init__(self, repo: str, *, app: str) -> None:
        if app:
            cause = f"it is private and the GitHub App {app} is not installed on it"
            fix = "install the App on the repository"
        else:
            cause = (
                "it is private, and Druks reads a private repository only through the GitHub "
                "App of the installation"
            )
            fix = "connect the GitHub App and install it on the repository"
        super().__init__(
            f"Druks cannot read the repository '{repo}'. It does not exist, or {cause}. "
            f"Check the name, or {fix}, and try again."
        )
        self.repo = repo


class GitHubOwnerUnknownError(DruksError):
    """GitHub makes a read-only token of a person for one owner, and nothing names that
    owner: no repository, and the App is installed on no account or on more than one."""

    def __init__(self, accounts: tuple[str, ...]) -> None:
        super().__init__(
            "GitHub makes a read-only token of a person for one owner. The GitHub App is "
            f"installed on: {', '.join(accounts) or 'no account'}. Give the workflow a "
            "repository, or install the App on one account."
        )


class GitHubRebaseError(DruksError):
    """A branch cannot move onto another: its change does not apply there, or the branch
    does not sit on the commit that the caller named."""


class GitHubAppNotActiveError(DruksError):
    """The GitHub App has no installation that is not suspended."""

    def __init__(self, app: str) -> None:
        super().__init__(
            f"The GitHub App {app} has no active installation. Install the App on an "
            "account, or unsuspend its installation."
        )


class GitHubUnavailableError(DruksError):
    """GitHub answered a read with an error, or did not answer. A later read can work."""
