import logging
from datetime import datetime

from druks.contrib.software_factory import exceptions
from druks.contrib.software_factory.app import SoftwareFactory
from druks.contrib.software_factory.contracts import ReviewWork
from druks.contrib.software_factory.datastructures import PullRequest
from druks.contrib.software_factory.enums import Resolution, Status
from druks.contrib.software_factory.models import ProjectRepo, WorkItem
from druks.contrib.software_factory.policy import CONFIG_FOLDER
from druks.contrib.software_factory.tasks import follow_blocker
from druks.contrib.software_factory.ticketing.enums import TicketStatus
from druks.contrib.software_factory.workflows import Build, Profile, PullRequestReview
from druks.db import atomic
from druks.models import Base
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.tickets import TicketTransitioned
from druks.signals import subscribe
from druks.workflows import WorkflowEvent

logger = logging.getLogger(__name__)


@subscribe(WorkflowEvent.SCHEDULED, workflow=Build)
async def new_build_claims_the_item(*, subject: WorkItem, **_: object) -> None:
    await subject.start_attempt()


@subscribe(WorkflowEvent.RETRIED, workflow=Build)
async def retried_build_clears_the_refusal(*, subject: WorkItem, **_: object) -> None:
    await subject.update(refusal=None)


@subscribe(WorkflowEvent.CANCELLED, workflow=Build)
async def cancelled_build_settles_the_item(*, subject: WorkItem, **_: object) -> None:
    """An operator cancellation explicitly abandons the work item."""
    if not subject.resolution:
        await subject.resolve(Resolution.CANCELLED, at=Base.utc_now())


@subscribe("github.pr_opened", is_fork=False)
async def pr_open_fills_the_item(*, repo: str, pr_number: int, branch: str, **_: object) -> None:
    """GitHub announces the PR that the implementer opened on the build's branch. A fork's
    PR never fills the item, because a fork can use any branch name. A redelivery finds
    the stored number and stops. A blocker can change or merge while the build has no PR,
    so a branch that follows a blocker's PR moves when its own PR opens."""
    item = await WorkItem.get_for_branch(repo=repo, branch=branch)
    if item and not item.pr_number:
        async with atomic():
            await item.update(pr_number=pr_number)
            await item.announce("build.pr_opened", repo=item.repo, pr_number=pr_number)
        if item.base_pr_number:
            await follow_blocker.enqueue(work_item_id=item.id)


@subscribe("github.pr_ready_for_review", is_fork=False)
async def ready_pr_starts_the_tickets_it_blocks(*, repo: str, pr_number: int, **_: object) -> None:
    """A build takes its PR out of draft when it asks for a review, with green CI and an agent
    review that asked for no changes. The build of each ticket that the PR blocks then
    starts on its branch."""
    if item := await WorkItem.get_for_pr(repo=repo, pr_number=pr_number):
        await _start_tickets_blocked_by(item.source, item.ticket_key)


@subscribe("github.pr_synchronized")
@subscribe("github.pr_closed", merged=True)
async def changed_blocker_moves_the_branches_built_on_it(
    *, repo: str, pr_number: int, **_: object
) -> None:
    """A push to a blocker's PR, or its merge, moves each branch that follows that PR onto
    the blocker's change. The move is a task: a failure there must not undo what this
    delivery settles."""
    for item in await WorkItem.list_built_on(repo=repo, pr_number=pr_number):
        await follow_blocker.enqueue(work_item_id=item.id)


@subscribe("github.pr_closed", merged=False)
async def closed_blocker_stops_the_builds_on_it(
    *, repo: str, pr_number: int, branch: str, **_: object
) -> None:
    """A blocker's PR that closes without a merge leaves its change on no branch that a build
    can take. Each build that follows it stops."""
    for item in await WorkItem.list_built_on(repo=repo, pr_number=pr_number):
        await Build.cancel(item, failure=f"{branch} (#{pr_number}) closed without a merge")


@subscribe(WorkflowEvent.RUNNING, workflow=Build)
async def build_start_marks_ticket_in_progress(
    *, subject: WorkItem, result: dict | None = None, **_: object
) -> None:
    # A merged reply ends the build. The merge already moved the ticket to Done.
    if not result or result["action"] != "merged":
        await subject.set_ticket_status(TicketStatus.IN_PROGRESS)


@subscribe(WorkflowEvent.PARKED, workflow=Build, gate=ReviewWork)
async def review_park_marks_ticket_in_review(*, subject: WorkItem, **_: object) -> None:
    # A merge can arrive before the gate parks, when there is no ask to answer yet.
    if subject.resolution == Resolution.MERGED:
        await ReviewWork.answer(subject, workflow=Build, action="merged")
    else:
        await subject.set_ticket_status(TicketStatus.IN_REVIEW)


@subscribe(WorkflowEvent.FINISHED, workflow=PullRequestReview)
async def finished_review_answers_the_build(
    *, subject: PullRequest, result: dict, **_: object
) -> None:
    """The build that handed over the pull request waits for the decision. A review that a
    person asked for has no build that waits. It answers no one."""
    if item := await WorkItem.get_for_pr(repo=subject.repo, pr_number=subject.number):
        await Build.answer(item, "review.completed", **result)


@subscribe(WorkflowEvent.FAILED, workflow=PullRequestReview)
@subscribe(WorkflowEvent.CANCELLED, workflow=PullRequestReview)
async def stopped_review_fails_the_build(
    *, subject: PullRequest, failure: str = "", **_: object
) -> None:
    # The build fails with the review's reason instead of waiting out the TTL.
    if item := await WorkItem.get_for_pr(repo=subject.repo, pr_number=subject.number):
        await Build.answer(item, "review.completed", failure=failure or "the review stopped")


@subscribe("github.repo_pushed", to_default_branch=True)
async def policy_push_reprofiles_the_repo(*, repo: str, paths: list, **_: object) -> None:
    # The operator edited the repo's build policy, or a script that the policy names. The
    # profile applies the policy again and builds the image of a changed rig.
    if any(path.startswith(CONFIG_FOLDER) for path in paths):
        project_repo = await ProjectRepo.get_for_repo(repo)
        if project_repo:
            await Profile.dispatch(project_repo, refresh_only=True)


# A review that GitHub recorded on an older commit says nothing about the head that a merge
# takes.
@subscribe(
    "github.pr_review_submitted", author_is_bot=False, author_can_write=True, is_latest_commit=True
)
async def pr_review_answers_the_build(
    *, repo: str, pr_number: int, action: str, reviewer: str, body: str, **_: object
) -> None:
    item = await WorkItem.get_for_pr(repo=repo, pr_number=pr_number)
    if item:
        status = await item.get_status(workflow=Build)
        if status.is_parked and status.gate == ReviewWork.name:
            await ReviewWork.answer(
                item,
                workflow=Build,
                action=action,
                reviewer=reviewer,
                body=body,
            )
        else:
            # A build that waits for its blocker's merge reads the review too.
            await Build.answer(
                item,
                "pr.changed",
                action=action,
                reviewer=reviewer,
                body=body,
            )


@subscribe("github.check_suite_completed")
@subscribe("github.commit_status_updated", is_pending=False)
async def finished_check_wakes_the_build(*, repo: str, branches: list, **_: object) -> None:
    """A build that waits on CI reads it again. A pending status cannot finish CI. A commit
    that no build delivered wakes no one."""
    for branch in branches:
        if item := await WorkItem.get_for_branch(repo=repo, branch=branch):
            await Build.answer(item, "check.completed")


@subscribe("github.pr_synchronized")
async def pr_push_wakes_the_build(*, repo: str, pr_number: int, **_: object) -> None:
    """A build that waits for GitHub to update its branch reads the head again."""
    if item := await WorkItem.get_for_pr(repo=repo, pr_number=pr_number):
        await Build.answer(item, "pr.synchronized")


@subscribe("github.pr_closed")
async def pr_close_settles_the_item(
    *, repo: str, pr_number: int, merged: bool, resolved_at: datetime | None, **_: object
) -> None:
    """GitHub announces the verdict on a PR that Druks owns. Every merge takes this path, a
    merge by Druks included. A stored verdict makes a redelivery a no-op. GitHub's verdict
    replaces an operator's cancel, because the PR can merge after Druks stops."""
    item = await WorkItem.get_for_pr(repo=repo, pr_number=pr_number)
    if item and item.resolution in (None, Resolution.CANCELLED):
        resolution = Resolution.MERGED if merged else Resolution.CLOSED
        await item.resolve(resolution, at=resolved_at)


@subscribe("github.issue_labeled")
async def issue_label_transitions_the_ticket(
    *,
    repo: str,
    number: int,
    issue_id: int,
    label: str,
    actor_id: int,
    title: str,
    url: str,
    assignee: str | None,
    assignee_id: int | None,
) -> None:
    """GitHub has no status field. A label is the status of a GitHub ticket."""
    await TicketTransitioned(
        source="github",
        ticket_id=str(issue_id),
        # Issue numbers repeat across repos. The key carries the repo.
        identifier=f"{repo}#{number}",
        status=label,
        title=title,
        url=url,
        # The issue's own repo is the build's repo. No label routes it elsewhere.
        project_name=repo,
        labels=[],
        team=None,
        actor_id=str(actor_id),
        assignee_id=str(assignee_id) if assignee_id else None,
        assignee_email=None,
        assignee_name=assignee,
    ).publish()


@subscribe("ticket.transitioned")
async def ticket_transition_drives_the_funnel(**ticket: object) -> None:
    """Dispatch a build when a ticket from the chosen tracker enters its trigger status."""
    settings = await SoftwareFactory.settings()
    trigger = settings.trigger_status
    # The board has a fixed trigger. The hidden setting can keep a value of another tracker.
    if settings.tracker == "druks":
        trigger = Status.READY_FOR_AGENT.label
    if ticket["source"] == settings.tracker and ticket["status"] == trigger:
        # The delivery succeeded. A raise answers 5xx. The tracker then delivers the same
        # ticket again.
        try:
            await Build.dispatch(ticket=ticket, project_repo=await ProjectRepo.lookup(ticket))
        except exceptions.TicketNotRoutable as error:
            logger.info("Ticket %s opens no build: %s", ticket["identifier"], error)
            # No work item exists, so the ticket is the one place that tells the person.
            if tracker := await SoftwareFactory.get_tracker():
                async with tracker:
                    try:
                        await tracker.add_comment(ticket["identifier"], str(error))
                    except tracker.known_exceptions:
                        logger.warning(
                            "Could not comment on ticket %s.", ticket["identifier"], exc_info=True
                        )
        except (
            exceptions.TicketAlreadyMerged,
            exceptions.TicketBlocked,
            exceptions.TicketRepoMismatch,
            ServiceNotConnectedError,
        ) as error:
            logger.info("Ticket %s opens no build: %s", ticket["identifier"], error)


@subscribe("ticket.transitioned")
async def done_ticket_starts_the_tickets_it_blocks(
    *, source: str, identifier: str, status: str, **_: object
) -> None:
    """Each ticket that a Done ticket blocks goes through the funnel again. One still at
    the trigger status builds, unless another blocker is open."""
    settings = await SoftwareFactory.settings()
    done_status = settings.done_status
    # The board has a fixed done status. The hidden setting can keep a value of another tracker.
    if settings.tracker == "druks":
        done_status = Status.DONE.label
    if status == done_status:
        await _start_tickets_blocked_by(source, identifier)


@subscribe("ticket.transitioned")
async def ticket_leaving_the_trigger_cancels_its_waiting_item(
    *, source: str, identifier: str, status: str, **_: object
) -> None:
    """A waiting ticket that leaves the trigger status never builds. After an earlier build,
    a ticket waits when Druks refused its last dispatch and it has no PR. The tracker reads
    the status again, because every GitHub label publishes a transition."""
    settings = await SoftwareFactory.settings()
    trigger = settings.trigger_status
    # The board has a fixed trigger. The hidden setting can keep a value of another tracker.
    if settings.tracker == "druks":
        trigger = Status.READY_FOR_AGENT.label
    if (
        status != trigger
        and (item := await WorkItem.get_for_ticket_key(source=source, ticket_key=identifier))
        and not item.resolution
        and (
            (item.refusal and not item.pr_number) or not (await item.get_status(workflow=Build)).run
        )
        and (tracker := await SoftwareFactory.get_tracker(source))
    ):
        async with tracker:
            is_at_trigger = await tracker.is_at_trigger(identifier)
        if not is_at_trigger:
            await item.resolve(Resolution.CANCELLED, at=Base.utc_now())


async def _start_tickets_blocked_by(source: str, key: str) -> None:
    """Send each ticket that this one blocks through the funnel again."""
    if tracker := await SoftwareFactory.get_tracker(source):
        async with tracker:
            tickets = await tracker.get_blocking(key)
        for ticket in tickets:
            await ticket_transition_drives_the_funnel(**ticket)
