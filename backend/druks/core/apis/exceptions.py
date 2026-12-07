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


class LinearAPIError(DruksError):
    """Raised when Linear's GraphQL endpoint returns a logical error.

    Distinct from ``httpx.HTTPError`` (transport / HTTP-status failures)
    so callers can catch both failure classes precisely.
    """


class JiraAPIError(DruksError):
    """Jira REST returned a non-2xx response. Distinct from ``httpx.HTTPError``
    (transport) so callers can ``except (httpx.HTTPError, JiraAPIError)``."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class UnknownTicketError(DruksError):
    """The tracker has no ticket under the given key. Each provider raises it
    from its own not-found signal, so callers can answer "that ticket doesn't
    exist" without knowing which provider spoke."""

    def __init__(self, key: str, tracker: str) -> None:
        super().__init__(f"{key} doesn't exist in {tracker}")
        self.key = key
        self.tracker = tracker


class TicketNotMovableError(DruksError):
    """The tracker's workflow does not let the ticket move to the status. The message
    names the statuses the ticket can move to."""


class TwilioError(DruksError):
    """Twilio did not accept a request. The message names the request and Twilio's status."""


class TwilioNotFoundError(TwilioError):
    """The Twilio account has no such resource."""
