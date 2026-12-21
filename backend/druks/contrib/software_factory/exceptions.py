from druks.api.exceptions import AgentApiError
from druks.exceptions import DruksError


class PrefixTakenError(AgentApiError):
    status_code = 409
    code = "PREFIX_TAKEN"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"Druks cannot derive an unused ticket prefix from project name {name!r}. "
            "Choose another name."
        )


class RepoTakenError(DruksError):
    def __init__(self, full_name: str, project_name: str) -> None:
        super().__init__(
            f"Project {project_name!r} already holds {full_name}. "
            "Remove the repo from that project first."
        )


class TicketNotFound(AgentApiError):
    status_code = 404
    code = "TICKET_NOT_FOUND"

    def __init__(self, ticket: str, tracker: str) -> None:
        super().__init__(f"{ticket} doesn't exist in {tracker}")


class TrackerRefused(AgentApiError):
    # The tracker failed the call: a revoked token, a status it does not know, or an outage.
    status_code = 502
    code = "TRACKER_REFUSED"

    def __init__(self, reason: str) -> None:
        super().__init__(f"The ticket tracker refused the request: {reason}")


class TrackerNotConfigured(AgentApiError):
    # The operator's problem, not the caller's: no tracker is selected or its
    # credentials are missing, so Software Factory cannot reach a ticket at all.
    status_code = 503
    code = "TRACKER_NOT_CONFIGURED"

    def __init__(self) -> None:
        super().__init__(
            "No ticket tracker is configured. Select one in the Software Factory settings. "
            "Linear, Jira, and GitHub also need their identity in "
            "Settings → Connections → Services."
        )


class RepoUnreachable(AgentApiError):
    status_code = 404
    code = "REPO_UNREACHABLE"

    def __init__(self, repo: str) -> None:
        super().__init__(
            f"The GitHub App cannot reach {repo}. Name the repo as owner/name, and add it "
            "to the repositories of the App on GitHub."
        )


class GitHubFailed(AgentApiError):
    # GitHub gave no answer, or an error answer, to a read that the request needs.
    status_code = 502
    code = "GITHUB_FAILED"


class TicketRepoMismatch(AgentApiError):
    status_code = 409
    code = "TICKET_REPO_MISMATCH"

    def __init__(self, ticket: str, repo: str) -> None:
        super().__init__(
            f"{ticket} already has a build in {repo}, so no build starts in another repo. "
            f"Start it with {repo}."
        )


class TicketNotRoutable(DruksError):
    def __init__(self, ticket: str) -> None:
        super().__init__(
            f"No project repo matches the project or labels of {ticket}, so no build starts. "
            "Add the repo to a project, or label a Linear or Jira ticket with the repo's name."
        )


class TicketBlocked(AgentApiError):
    status_code = 409
    code = "TICKET_BLOCKED"

    def __init__(self, ticket: str, blockers: list[str]) -> None:
        super().__init__(
            f"{ticket} is blocked by {', '.join(blockers)}, so no build starts until they are done."
        )


class TicketBlocksItself(AgentApiError):
    status_code = 409
    code = "TICKET_BLOCKS_ITSELF"

    def __init__(self, ticket: str) -> None:
        super().__init__(f"{ticket} cannot block itself. Remove {ticket} from blocked_by.")


class TeamSetupMissing(DruksError):
    def __init__(self, team: str, missing: str) -> None:
        super().__init__(
            f"Linear team {team} has no {missing}, so Druks cannot create the split's tickets. "
            "Add it in Linear, then retry the run."
        )


class TicketDeleted(DruksError):
    def __init__(self, ticket: str) -> None:
        super().__init__(
            f"{ticket}, which this split created, is in Linear's trash. Restore it, then "
            "retry the run."
        )


class TicketAlreadyMerged(AgentApiError):
    status_code = 409
    code = "TICKET_ALREADY_MERGED"

    def __init__(self, ticket: str) -> None:
        super().__init__(f"The pull request for {ticket} already merged, so no build starts.")


class AssigneeNotFound(AgentApiError):
    status_code = 404
    code = "ASSIGNEE_NOT_FOUND"

    def __init__(self, account_id: str) -> None:
        super().__init__(f"No account {account_id}.")
