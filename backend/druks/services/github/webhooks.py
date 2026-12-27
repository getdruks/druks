from datetime import UTC, datetime
from typing import ClassVar

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.apps.fetcher import evict_files, evict_repo
from druks.services import tickets
from druks.services.exceptions import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from .services import Github

_REVIEW_ACTION = {"APPROVED": "approve", "CHANGES_REQUESTED": "request_changes"}


class PullRequestEvent(WebhookEvent):
    """The fields of each change to a pull request."""

    repo: str
    pr_number: int
    branch: str
    is_fork: bool
    base_branch: str
    head_sha: str
    title: str
    body: str
    draft: bool
    author: str
    author_can_write: bool
    requested_reviewers: list[str]
    requested_reviewer_ids: list[int]


class PullRequestOpened(PullRequestEvent):
    name = "github.pr_opened"
    event_label = "A pull request opens in GitHub"


class PullRequestSynchronized(PullRequestEvent):
    name = "github.pr_synchronized"
    event_label = "A pull request gets new commits in GitHub"


class PullRequestEdited(PullRequestEvent):
    name = "github.pr_edited"
    event_label = "Somebody edits a pull request in GitHub"


class PullRequestReadyForReview(PullRequestEvent):
    name = "github.pr_ready_for_review"
    event_label = "A pull request is ready for review in GitHub"


class PullRequestReviewRequested(PullRequestEvent):
    name = "github.pr_review_requested"
    event_label = "Somebody asks for a review of a pull request in GitHub"
    requested_reviewer: str | None
    requested_reviewer_id: int | None


class PullRequestReviewSubmitted(WebhookEvent):
    name = "github.pr_review_submitted"
    event_label = "A pull request gets a review in GitHub"
    repo: str
    pr_number: int
    branch: str
    action: str
    reviewer: str
    author_is_bot: bool
    author_can_write: bool
    body: str
    is_latest_commit: bool


class PullRequestReviewDismissed(WebhookEvent):
    name = "github.pr_review_dismissed"
    event_label = "Somebody dismisses a review of a pull request in GitHub"
    repo: str
    pr_number: int
    branch: str
    reviewer: str
    dismissed_by: str
    is_latest_commit: bool


class PullRequestCommented(WebhookEvent):
    name = "github.pr_commented"
    event_label = "A pull request gets a comment in GitHub"
    repo: str
    pr_number: int
    comment_id: int
    body: str
    author: str
    author_is_bot: bool
    author_can_write: bool
    actor_id: str
    review_thread_id: int | None


class PullRequestClosed(WebhookEvent):
    name = "github.pr_closed"
    event_label = "A pull request merges or closes in GitHub"
    repo: str
    pr_number: int
    branch: str
    merged: bool
    resolved_at: datetime | None


class IssueLabeled(WebhookEvent):
    name = "github.issue_labeled"
    event_label = "An issue gets a label in GitHub"
    repo: str
    number: int
    issue_id: int
    label: str
    actor_id: int
    title: str
    url: str
    assignee: str | None
    assignee_id: int | None


class CheckSuiteCompleted(WebhookEvent):
    name = "github.check_suite_completed"
    event_label = "A check suite completes in GitHub"
    repo: str
    head_sha: str
    branches: list[str]


class CheckRunCompleted(WebhookEvent):
    name = "github.check_run_completed"
    event_label = "A check run completes in GitHub"
    repo: str
    head_sha: str
    branches: list[str]
    check_name: str
    conclusion: str


class CommitStatusUpdated(WebhookEvent):
    name = "github.commit_status_updated"
    event_label = "A commit gets a status in GitHub"
    repo: str
    head_sha: str
    branches: list[str]
    state: str
    is_pending: bool


class RepoPushed(WebhookEvent):
    name = "github.repo_pushed"
    event_label = "Somebody pushes to a repository in GitHub"
    repo: str
    to_default_branch: bool
    paths: list[str]


class GitHubEvents(Webhook):
    """Verifies the GitHub HMAC, then publishes each event as a normalized fact."""

    provider = "github"
    category = "events"
    SIGNATURE_HEADER: ClassVar[str] = "x-hub-signature-256"
    EVENT_HEADER: ClassVar[str] = "x-github-event"
    DELIVERY_HEADER: ClassVar[str] = "x-github-delivery"

    async def request_is_authentic(self) -> bool:
        # The delivery secret is on the row of the connected App. Without it, Druks cannot
        # verify a delivery, so it refuses the delivery before any handler runs.
        try:
            identity = await Github.get()
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "GitHub is not connected — connect it in Settings → Connections.",
            ) from error
        if secret := identity.secrets.get("webhook_secret"):
            verify_hmac_sha256(
                self.raw_body, self.request.headers.get(self.SIGNATURE_HEADER), secret
            )
            return True
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "The GitHub connection has no webhook secret. Paste the App's webhook secret "
            "in Settings → Connections.",
        )

    def get_delivery_key(self) -> str:
        return self.request.headers[self.DELIVERY_HEADER]

    def get_action(self) -> str:
        event = self.request.headers[self.EVENT_HEADER]
        action = self.data.get("action")
        return f"{event}_{action}" if action else event

    def get_actor_id(self) -> str | None:
        # Most deliveries carry the sender, not all of them.
        if sender := self.data.get("sender"):
            return str(sender["id"])

    async def on_installation_created(self) -> Response:
        await Github.save_installations()
        return _accepted()

    # An account can remove the App at GitHub after the install.
    on_installation_deleted = on_installation_created

    async def on_pull_request_review_submitted(self) -> Response:
        sender = self.data["sender"]
        review, pull_request = self.data["review"], self.data["pull_request"]
        action = _REVIEW_ACTION.get(review["state"].upper())
        if action:
            await PullRequestReviewSubmitted(
                repo=_repo_name(self.data),
                pr_number=pull_request["number"],
                branch=pull_request["head"]["ref"],
                action=action,
                reviewer=sender["login"],
                author_is_bot=sender["type"] == "Bot",
                author_can_write=await self._can_write(sender, review["author_association"]),
                body=review["body"] or "",  # body is nullable on an approve
                is_latest_commit=review["commit_id"] == pull_request["head"]["sha"],
            ).publish()
        return _accepted()

    async def on_pull_request_review_dismissed(self) -> Response:
        review, pull_request = self.data["review"], self.data["pull_request"]
        await PullRequestReviewDismissed(
            repo=_repo_name(self.data),
            pr_number=pull_request["number"],
            branch=pull_request["head"]["ref"],
            # The sender is the person who dismisses the review, not its author.
            reviewer=review["user"]["login"],
            dismissed_by=self.data["sender"]["login"],
            is_latest_commit=review["commit_id"] == pull_request["head"]["sha"],
        ).publish()
        return _accepted()

    async def on_issue_comment_created(self) -> Response:
        # GitHub files pull-request comments under issues; only those carry ``pull_request``.
        issue = self.data["issue"]
        if "pull_request" in issue:
            await self._publish_pull_request_comment(issue["number"])
        else:
            await tickets.TicketCommented(
                **self._ticket(issue), **await self._comment(), parent_id=None
            ).publish()
        return _accepted()

    async def on_pull_request_review_comment_created(self) -> Response:
        comment = self.data["comment"]
        await self._publish_pull_request_comment(
            self.data["pull_request"]["number"],
            review_thread_id=comment.get("in_reply_to_id") or comment["id"],
        )
        return _accepted()

    async def _publish_pull_request_comment(
        self, pr_number: int, *, review_thread_id: int | None = None
    ) -> None:
        """Publish a comment on a pull request. An inline comment names the review comment
        GitHub takes replies under."""
        await PullRequestCommented(
            repo=_repo_name(self.data),
            pr_number=pr_number,
            **await self._comment(),
            actor_id=str(self.data["sender"]["id"]),
            review_thread_id=review_thread_id,
        ).publish()

    async def _comment(self) -> dict:
        """The fields of each comment event, for the comment in this delivery."""
        sender, comment = self.data["sender"], self.data["comment"]
        return {
            "comment_id": comment["id"],
            "body": comment["body"],
            "author": sender["login"],
            "author_is_bot": sender["type"] == "Bot",
            "author_can_write": await self._can_write(sender, comment["author_association"]),
        }

    async def _can_write(self, user: dict, association: str) -> bool:
        """Whether ``user`` can write to the delivery's repo."""
        # A member or a collaborator does not always have write access.
        if association == "OWNER":
            return True
        if user["type"] == "Bot":
            return False
        repo = _repo_name(self.data)
        github = await Github.get_client(repo)
        return await github.can_write(repo, user["login"])

    async def on_issues_labeled(self) -> Response:
        """Publish a label that a person or this App put on an issue. Another App's
        label acts for no one here."""
        sender, issue = self.data["sender"], self.data["issue"]
        # GitHub names an App's bot user after the App's slug.
        own_bot = f"{(await Github.get()).identity['slug']}[bot]"
        if sender["type"] == "User" or sender["login"] == own_bot:
            assignee = issue.get("assignee") or {}
            await IssueLabeled(
                repo=_repo_name(self.data),
                number=issue["number"],
                issue_id=issue["id"],
                label=self.data["label"]["name"],
                actor_id=sender["id"],
                title=issue["title"],
                url=issue["html_url"],
                assignee=assignee.get("login"),
                assignee_id=assignee.get("id"),
            ).publish()
        return _accepted()

    async def on_issues_opened(self) -> Response:
        return await self._publish_ticket(tickets.TicketCreated)

    async def on_issues_edited(self) -> Response:
        return await self._publish_ticket(tickets.TicketUpdated)

    async def on_issues_reopened(self) -> Response:
        return await self._publish_ticket(tickets.TicketUpdated)

    async def _publish_ticket(self, event: type[tickets.TicketEvent]) -> Response:
        """Publish a change to an issue. GitHub sends a pull request's own changes as
        ``pull_request`` events, so these are issues only."""
        issue = self.data["issue"]
        await event(**self._ticket(issue)).publish()
        return _accepted()

    def _ticket(self, issue: dict) -> dict:
        """The fields of each ticket event, for one issue."""
        repo = _repo_name(self.data)
        return {
            "source": "github",
            # The identifier changes when the repo is renamed; the id does not.
            "ticket_id": str(issue["id"]),
            # Issue numbers repeat across repos, so the key carries the repo.
            "identifier": f"{repo}#{issue['number']}",
            "title": issue["title"],
            "url": issue["html_url"],
            # The issue's repo is where it belongs, as ``ticket.transitioned`` has it.
            "project_name": repo,
            "labels": [label["name"] for label in issue["labels"]],
            "team": None,
            "actor_id": str(self.data["sender"]["id"]),
        }

    async def on_pull_request_opened(self) -> Response:
        return await self._publish_pull_request(PullRequestOpened)

    async def on_pull_request_synchronize(self) -> Response:
        return await self._publish_pull_request(PullRequestSynchronized)

    async def on_pull_request_edited(self) -> Response:
        return await self._publish_pull_request(PullRequestEdited)

    async def on_pull_request_ready_for_review(self) -> Response:
        return await self._publish_pull_request(PullRequestReadyForReview)

    async def on_pull_request_review_requested(self) -> Response:
        # GitHub names no person when it asks a team.
        reviewer = self.data.get("requested_reviewer") or {}
        return await self._publish_pull_request(
            PullRequestReviewRequested,
            requested_reviewer=reviewer.get("login"),
            requested_reviewer_id=reviewer.get("id"),
        )

    async def _publish_pull_request(
        self, event: type[PullRequestEvent], **review_request: str | int | None
    ) -> Response:
        """Publish ``event`` with the facts of the pull request of the delivery.
        ``review_request`` are the facts that only a request for a review has."""
        pull_request = self.data["pull_request"]
        reviewers = pull_request["requested_reviewers"]
        repo = _repo_name(self.data)
        head_repo = pull_request["head"]["repo"]
        # GitHub nulls the head repo after the fork is deleted.
        is_fork = not head_repo or head_repo["full_name"] != repo
        await event(
            repo=repo,
            pr_number=pull_request["number"],
            branch=pull_request["head"]["ref"],
            is_fork=is_fork,
            base_branch=pull_request["base"]["ref"],
            head_sha=pull_request["head"]["sha"],
            title=pull_request["title"],
            body=pull_request["body"] or "",
            draft=pull_request["draft"],
            author=pull_request["user"]["login"],
            author_can_write=await self._can_write(
                pull_request["user"], pull_request["author_association"]
            ),
            requested_reviewers=[person["login"] for person in reviewers],
            requested_reviewer_ids=[person["id"] for person in reviewers],
            **review_request,
        ).publish()
        return _accepted()

    async def on_pull_request_closed(self) -> Response:
        pull_request = self.data["pull_request"]
        merged = pull_request["merged"]
        # GitHub's own clock for the verdict, so a redelivered or backfilled close
        # sorts where it happened. A payload missing it leaves receipt time.
        announced = pull_request["merged_at"] if merged else pull_request["closed_at"]
        resolved_at = datetime.fromisoformat(announced) if announced else datetime.now(UTC)
        await PullRequestClosed(
            repo=_repo_name(self.data),
            pr_number=pull_request["number"],
            branch=pull_request["head"]["ref"],
            merged=merged,
            resolved_at=resolved_at,
        ).publish()
        return _accepted()

    async def on_check_suite_completed(self) -> Response:
        check_suite = self.data["check_suite"]
        # A suite on a fork's commit or a tag has no head branch.
        branch = check_suite["head_branch"]
        await CheckSuiteCompleted(
            repo=_repo_name(self.data),
            head_sha=check_suite["head_sha"],
            branches=[branch] if branch else [],
        ).publish()
        return _accepted()

    async def on_check_run_completed(self) -> Response:
        check_run = self.data["check_run"]
        # A run on a fork's commit or a tag has no head branch.
        branch = check_run["check_suite"]["head_branch"]
        await CheckRunCompleted(
            repo=_repo_name(self.data),
            head_sha=check_run["head_sha"],
            branches=[branch] if branch else [],
            check_name=check_run["name"],
            conclusion=check_run["conclusion"],
        ).publish()
        return _accepted()

    async def on_status(self) -> Response:
        await CommitStatusUpdated(
            repo=_repo_name(self.data),
            head_sha=self.data["sha"],
            branches=[branch["name"] for branch in self.data["branches"]],
            state=self.data["state"],
            is_pending=self.data["state"] == "pending",
        ).publish()
        return _accepted()

    async def on_push(self) -> Response:
        repository = self.data["repository"]
        repo = repository["full_name"]
        to_default_branch = self.data["ref"] == f"refs/heads/{repository['default_branch']}"
        paths = sorted(
            {
                path
                for commit in self.data["commits"]
                for changeset in (commit["added"], commit["removed"], commit["modified"])
                for path in changeset
            }
        )
        if to_default_branch:
            # Before the announcement, so no subscriber reads an old cached copy. A
            # force-push can rewind the branch without listing the files it changed.
            if self.data["forced"]:
                evict_repo(repo=repo)
            else:
                evict_files(repo=repo, paths=paths)
        # Normalized facts only — which paths matter is each subscriber's call.
        await RepoPushed(repo=repo, to_default_branch=to_default_branch, paths=paths).publish()
        return _accepted()


def _accepted() -> Response:
    return JSONResponse({"accepted": True})


def _repo_name(payload: dict) -> str:
    return payload["repository"]["full_name"]
