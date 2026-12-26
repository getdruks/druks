import logging
import time
from collections.abc import Sequence

from pydantic import BaseModel, Field

from druks import ui
from druks.accounts import Account
from druks.apps.exceptions import AppConfigError
from druks.apps.fetcher import fetch_file
from druks.contrib.software_factory.contracts import (
    CiReport,
    ImplementationOutput,
    ReviewReport,
    ReviewWork,
)
from druks.contrib.software_factory.enums import HumanFeedbackAction, Resolution, ReviewDecision
from druks.contrib.software_factory.models import ProjectRepo, WorkItem
from druks.contrib.software_factory.ticketing.enums import TicketStatus
from druks.db import db_session
from druks.mcp.inbound import get_druks_mcp_server
from druks.sandbox import Sandbox, SandboxMcpServer, SandboxSecret
from druks.sandbox.layout import get_related_root, get_work_root
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.github import Github
from druks.settings import get_settings
from druks.skills.models import Skill
from druks.workflows import FatalError, WaitTimeout, Workflow, step
from druks.workspaces import RepoWorkspace

from .app import SoftwareFactory
from .constants import (
    BLOCKER_POLL_SECONDS,
    BLOCKER_TTL_SECONDS,
    BRANCH_UPDATE_TTL_SECONDS,
    BUILD_STEPS,
    CI_POLL_SECONDS,
    CI_REGISTER_SECONDS,
    CI_TTL_SECONDS,
    GITHUB_MCP_NAME,
    GITHUB_MCP_URL,
    MERGE_STATE_REASONS,
    TICKET_TOOLS,
)
from .datastructures import PullRequest
from .exceptions import TicketAlreadyMerged, TicketBlocked, TicketRepoMismatch
from .github import get_review_actor
from .journal import BuildJournal
from .policy import PlanGate, RepoPolicy
from .prompt_context import BuildPromptContext

logger = logging.getLogger(__name__)


async def get_project_repos(repo: str) -> tuple[str, ...]:
    # The repo, then the project's other repos, which agents clone on demand.
    project_repo = await ProjectRepo.get_for_repo(repo)
    siblings = await project_repo.get_siblings() if project_repo else []
    return (repo, *(sibling.full_name for sibling in siblings))


class BuildWorkspace(RepoWorkspace):
    github_access = "write"

    @property
    def workspace_root(self) -> str:
        return get_work_root(self.host.ssh_username)

    @classmethod
    async def get_skills(cls, subject) -> tuple[str, ...]:
        project_repo = await ProjectRepo.get_for_repo(subject.repo, raise_on_missing=True)
        return tuple(project_repo.effective_profile.get("recommended_skills", []))

    @classmethod
    async def get_rig(cls, subject) -> Sandbox | None:
        project_repo = await ProjectRepo.get_for_repo(subject.repo, raise_on_missing=True)
        if rig := project_repo.effective_profile.get("rig"):
            return Sandbox(**rig)

    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        return [
            SandboxSecret(
                name=cls.github.slug,
                secret_id=(await cls.github.get()).id,
                resources=await get_project_repos(subject.repo),
                host=cls.github.host,
                access=cls.github_access,
            )
        ]

    @classmethod
    async def get_mcp_servers(cls, subject) -> tuple[SandboxMcpServer, ...]:
        github = SandboxMcpServer(
            name=GITHUB_MCP_NAME,
            url=GITHUB_MCP_URL,
            secret_id=(await cls.github.get()).id,
            resources=await get_project_repos(subject.repo),
            access=cls.github_access,
        )
        if (await SoftwareFactory.settings()).tracker == "druks":
            return (github, get_druks_mcp_server(allowed_tools=TICKET_TOOLS))
        return (github,)

    async def prepare(self) -> None:
        # Agents clone related repos on demand. The --add-dir target must exist first.
        related_root = get_related_root(self.host.ssh_username)
        await self.host.exec(["mkdir", "-p", related_root], timeout=10.0)
        await super().prepare()

    def get_agent_run_kwargs(self, **kwargs) -> dict:
        # Never the repo cwd. Claude hangs with no output on ``--add-dir <cwd>``.
        kwargs = super().get_agent_run_kwargs(**kwargs)
        kwargs["add_dirs"] = (get_related_root(self.host.ssh_username),)
        return kwargs


class Build(Workflow):
    subject = WorkItem
    steps_reuse_sandbox = True
    workspace_class = BuildWorkspace
    journal_class = BuildJournal
    journal: BuildJournal

    class Settings(BaseModel):
        plan_gate: PlanGate = Field(
            default="human",
            title="Plan gate",
            description="Choose who approves the plan before implementation.",
            json_schema_extra={
                "choice_details": {
                    "human": {
                        "label": "Human review",
                        "help": "You approve every plan. The machine reviewer does not run.",
                    },
                    "machine": {
                        "label": "Machine review",
                        "help": (
                            "The machine reviewer checks once. "
                            "Implementation starts without your approval."
                        ),
                    },
                    "machine_then_human": {
                        "label": "Machine then human",
                        "help": "The machine reviewer checks once. You then approve the plan.",
                    },
                    "adaptive": {
                        "label": "Adaptive review",
                        "help": (
                            "An approved high-confidence plan starts directly. "
                            "All other plans need your approval."
                        ),
                    },
                },
            },
        )
        max_implementation_revisions: int = Field(
            default=5,
            ge=1,
            le=20,
            title="Max implementation revisions",
            description="Implement/review round-trips before parking for a human.",
        )

    @classmethod
    async def dispatch(cls, *, ticket: dict, project_repo: ProjectRepo) -> str:
        # A ticket at the trigger status, or an agent's start, opens a build. An active
        # build announces nothing again. The ticket takes its status here. The first
        # build of a ticket makes its work item in the project repo. The ticket keeps
        # that repo.
        item = await WorkItem.get_for_ticket_key(
            source=ticket["source"], ticket_key=ticket["identifier"]
        )
        if item:
            if item.resolution == Resolution.MERGED:
                raise TicketAlreadyMerged(ticket["identifier"])
            if item.repo.lower() != project_repo.full_name.lower():
                raise TicketRepoMismatch(ticket["identifier"], item.repo)
            await item.update(title=ticket["title"], ticket_url=ticket["url"])
            status = await item.get_status(workflow=cls)
            if status.is_active:
                is_reviewing = status.gate == ReviewWork.name
                await item.set_ticket_status(
                    TicketStatus.IN_REVIEW if is_reviewing else TicketStatus.IN_PROGRESS
                )
                return status.run
        else:
            item = await WorkItem.create(
                project=project_repo.project,
                source=ticket["source"],
                title=ticket["title"] or ticket["identifier"],
                ticket_key=ticket["identifier"],
                ticket_url=ticket["url"],
                repo=project_repo.full_name,
            )
        try:
            await Github.get()
        except ServiceNotConnectedError as error:
            await item.announce("build.rejected", reason=str(error))
            raise
        account_id = None
        blockers = {}
        base_blocker = None
        if tracker := await SoftwareFactory.get_tracker():
            async with tracker:
                blockers = await tracker.get_blocked_by(ticket["identifier"])
                if open_blockers := [key for key, is_open in blockers.items() if is_open]:
                    base_blocker = await cls._get_blocker_to_build_on(item, blockers)
                    if not base_blocker:
                        await item.announce("build.waiting", blockers=open_blockers)
                        raise TicketBlocked(ticket["identifier"], open_blockers)
                account_id = await tracker.get_account_id(ticket["assignee_id"])
        assignee_github_login = None
        # The assignee's own GitHub sign-in names their login, so the plan does not search
        # GitHub for it.
        if account_id:
            assignee = await Account.get(id=account_id)
            if sign_ins := await Github.list_for_account(assignee):
                assignee_github_login = sign_ins[0].row.identity["login"]
        return await cls.start(
            subject=item,
            account_id=account_id,
            assignee_email=ticket["assignee_email"],
            assignee_name=ticket["assignee_name"],
            assignee_github_login=assignee_github_login,
            blockers=list(blockers),
            base_ticket=base_blocker.ticket_key if base_blocker else None,
        )

    @classmethod
    async def _get_blocker_to_build_on(
        cls, item: WorkItem, blockers: dict[str, bool]
    ) -> WorkItem | None:
        """The blocker whose branch the ticket starts on, or None. That blocker is the only
        open one, and its PR is out of draft. No other blocker has work in this repo: a
        branch holds the change of one blocker, and a blocker that merged is not on
        another's branch."""
        in_repo = []
        for key in blockers:
            blocker = await WorkItem.get_for_ticket_key(source=item.source, ticket_key=key)
            if blocker and blocker.repo.lower() == item.repo.lower():
                in_repo.append(blocker)
        open_keys = [key for key, is_open in blockers.items() if is_open]
        blocker = in_repo[0] if len(in_repo) == 1 else None
        if blocker and blocker.has_open_pr and open_keys == [blocker.ticket_key]:
            github = await Github.get_client(item.repo)
            pull_request = await github.get_pull_request(item.repo, blocker.pr_number)
            if pull_request["state"] == "open" and not pull_request["draft"]:
                return blocker

    async def run_multistep(
        self,
        assignee_email: str | None = None,
        assignee_name: str | None = None,
        assignee_github_login: str | None = None,
        blockers: tuple[str, ...] = (),
        base_ticket: str | None = None,
    ) -> dict[str, str | int] | None:
        """Return the pull request that the build delivered. A build that delivers none
        returns nothing."""
        # Steps read the policy, the profile, the settings, and the blockers. A replay
        # then reuses what they read.
        policy_and_profile = await self._load_policy_and_profile()
        self._policy = RepoPolicy.model_validate(policy_and_profile["policy"])
        self._profile = policy_and_profile["profile"]
        self._settings = await self._load_settings()
        self._blockers = await self._load_blockers()
        self._base = next((blocker for blocker in self._blockers if "branch" in blocker), None)

        if await self._plan_phase():
            if self.journal.plan.tickets:
                keys = await self._split()
                new_tickets = [
                    f"{keys[ticket.repo]} {ticket.title}" for ticket in self.journal.plan.tickets
                ]
                await self._report_step("Plan", new_tickets=new_tickets)
            else:
                await self._implement_phase()
                repo = (await self.subject).repo
                return {
                    "repo": repo,
                    "pr_number": self.pr_number,
                    "url": f"https://github.com/{repo}/pull/{self.pr_number}",
                }

    async def _report_step(
        self,
        current_step: str,
        *,
        status: str = "in progress",
        message: str = "",
        requested_changes: Sequence[str] = (),
        new_tickets: Sequence[str] = (),
    ) -> None:
        """Show the status of the build, with ``current_step`` in progress."""
        work_item = await self.subject
        # A build that divided its ticket does no step after the plan.
        steps = BUILD_STEPS[:1] if new_tickets else BUILD_STEPS
        position = steps.index(current_step)
        progress_steps = []
        for index, label in enumerate(steps):
            if index < position:
                step_status = ui.StatusValue("done", tone="success")
            elif index == position:
                step_status = ui.StatusValue(status, tone="active")
            else:
                step_status = ui.StatusValue("to do")
            progress_steps.append(ui.ProgressStep(label=label, status=step_status))
        blocks: list[ui.Block] = [ui.Progress("Build", steps=progress_steps)]
        if requested_changes:
            blocks.append(ui.List(requested_changes, title="Requested changes"))
        if new_tickets:
            blocks.append(ui.List(new_tickets, title="New tickets"))
        if message:
            blocks.append(ui.Callout(message))
        links = []
        if self.pr_number:
            pull_request = f"https://github.com/{work_item.repo}/pull/{self.pr_number}"
            links.append(ui.Link(f"Pull request #{self.pr_number}", url=pull_request))
        ticket = None
        if work_item.ticket_url:
            ticket = ui.Link(url=work_item.ticket_url)
        card = ui.Card(
            title=work_item.ticket_key,
            description=work_item.title,
            link=ticket,
            blocks=blocks,
            controls=links,
        )
        await self.report([card])

    async def get_prompt_context(self, **context) -> dict:
        work_item = await self.subject
        project_repo = await ProjectRepo.get_for_repo(work_item.repo, raise_on_missing=True)
        endpoint = get_settings().urls.endpoint.rstrip("/")
        work_item_url = f"{endpoint}/software_factory/work-items/{work_item.id}" if endpoint else ""
        prompt_context = BuildPromptContext(
            repo=work_item.repo,
            work_item_url=work_item_url,
            branch=work_item.branch,
            pr_number=self.pr_number,
            ticket_ref=work_item.ticket_key,
            source=work_item.source,
            assignee_name=self.input.assignee_name,
            assignee_email=self.input.assignee_email,
            assignee_github_login=self.input.assignee_github_login,
            related_repos=await project_repo.get_siblings(),
            skills=await Skill.list_delivered(
                db_session(), self._profile.get("recommended_skills", [])
            ),
            blockers=self._blockers,
            # The branch follows its blocker's PR from its creation until Druks moves it onto
            # the default branch.
            base_branch=self._base["branch"] if work_item.base_pr_number else None,
            journal=self.journal,
        )
        return {
            "verification": await self._policy.verification_block(
                profile=self._profile, repo=work_item.repo
            ),
            "build": prompt_context,
            **await super().get_prompt_context(**context),
        }

    @step
    async def _load_policy_and_profile(self) -> dict:
        repo = (await self.subject).repo
        policy = await RepoPolicy.resolve(repo)
        project_repo = await ProjectRepo.get_for_repo(repo, raise_on_missing=True)
        return {
            "policy": policy.model_dump(mode="json"),
            "profile": project_repo.effective_profile,
        }

    @step
    async def _load_settings(self) -> "Build.Settings":
        # Replay reuses the settings that the run started with, not later edits.
        return await self.settings()

    @step
    async def _load_blockers(self) -> list[dict]:
        """Each blocker's ticket key, or its PR when Druks built it. The blocker that the
        build starts on carries its branch."""
        source = (await self.subject).source
        blockers = []
        for key in self.input.blockers:
            item = await WorkItem.get_for_ticket_key(source=source, ticket_key=key)
            if item and (item.resolution == Resolution.MERGED or item.has_open_pr):
                blocker = {"repo": item.repo, "pr_number": item.pr_number, "title": item.title}
                if key == self.input.base_ticket and item.has_open_pr:
                    blocker["branch"] = item.branch
                blockers.append(blocker)
            else:
                blockers.append({"ticket_key": key, "pr_number": None})
        return blockers

    async def _plan_phase(self) -> bool:
        """Return True when the machine reviewer or a person approves the plan."""
        plan_gate = self._policy.plan_approval_gate(self._settings.plan_gate)
        answered_questions: list[dict[str, str]] = []
        operator_note = ""
        requested_changes: list[str] = []
        status = "writing the plan"
        message = ""
        critique = ""
        is_reviewed = False
        while True:
            await self._report_step(
                "Plan", status=status, message=message, requested_changes=requested_changes
            )
            plan = await SoftwareFactory.generate_plan(
                answered_questions=answered_questions,
                operator_note=operator_note,
                reviewer_notes=critique,
            )
            # The planner could not read the ticket or the repo. No review can fix missing
            # access. The run fails here with the planner's reason.
            if plan.status == "blocked":
                raise FatalError(plan.plan_markdown)
            # Druks asks only the Linear planner for a split. Only Linear can write one.
            if plan.tickets and (await self.subject).source != "linear":
                raise FatalError(
                    "The planner proposed a split. Druks refuses it, because only a Linear ticket "
                    "can split. Move the ticket to the trigger status again for a new plan."
                )
            critique = ""
            # A split writes tickets to the tracker. Only a person approves it.
            if not plan.questions and not plan.tickets:
                if plan_gate != "human" and not is_reviewed:
                    # The machine reviewer gets one pass per run. A critique goes into
                    # one redraft, which continues without a second review.
                    is_reviewed = True
                    machine_review = await SoftwareFactory.review_plan()
                    if machine_review.decision == ReviewDecision.REQUEST_CHANGES:
                        critique = machine_review.body
                        continue
                    if plan_gate == "machine":
                        return True
                    if (
                        plan_gate == "adaptive"
                        and plan.confidence == "high"
                        and plan.acceptance_criteria
                    ):
                        return True
                elif plan_gate == "machine":
                    return True
            # Druks says what the build waits for. This report has no message of its own.
            await self._report_step("Plan", requested_changes=requested_changes)
            operator_reply = await self.review(questions=plan.questions)
            if plan.is_confirmed_by(operator_reply):
                return True
            answered_questions = plan.get_answered_questions(operator_reply.answers)
            operator_note = operator_reply.note
            requested_changes = [
                f"{answered['question']} {answered['answer']}" for answered in answered_questions
            ]
            if operator_note:
                requested_changes.append(operator_note)
            status = "revising the plan"
            message = "No action needed right now. Druks returns with the revised plan."

    @step
    async def _split(self) -> dict[str, str]:
        """Create the approved tickets under the spike, then put the spike at rest, because
        the tickets now carry the work. Return the key of each new ticket by its repo."""
        spike = await self.subject
        tickets = self.journal.plan.tickets
        async with await SoftwareFactory.get_tracker() as tracker:
            parent = await tracker.get_ticket(spike.ticket_key)
            keys = {}
            for ticket in tickets:
                # A repo's name routes a ticket to it. The label is the name after the owner.
                keys[ticket.repo] = await tracker.create_ticket(
                    f"{spike.source}:{spike.ticket_key}:{ticket.repo}",
                    team=parent["team"],
                    parent=parent["ticket_id"],
                    label=ticket.repo.rsplit("/", 1)[-1],
                    title=ticket.title,
                    description=ticket.description,
                )
            for ticket in tickets:
                await tracker.add_blockers(
                    keys[ticket.repo], [keys[blocker] for blocker in ticket.blocked_by]
                )
        await spike.release_ticket()
        return keys

    async def _implement_phase(self) -> None:
        await self._create_branch()
        status = "implementing the plan"
        while True:
            previous_delivery = self.journal.last_implementation
            requested_changes = []
            if self.journal.revision_request:
                requested_changes.append(self.journal.revision_request)
            await self._report_step("Implement", status=status, requested_changes=requested_changes)
            delivery = await self.implement()
            status = "changing the pull request"
            can_revise = (
                self.journal.implementation_revision < self._settings.max_implementation_revisions
            )
            await self._report_step("Draft pull request", status="waiting for CI")
            ci_report = await self._wait_for_ci()
            # The implementer pushes nothing when no red check comes from its diff, and it
            # can rerun such a check. Druks thus reads CI on that head again. Red CI there
            # goes on to the review, because the implementer has already seen it.
            has_pushed = not previous_delivery or delivery.head_sha != previous_delivery.head_sha
            if ci_report.conclusion == "red" and has_pushed and can_revise:
                continue
            await self._report_step("Review", status="reviewing the pull request")
            review = await self._review_work()
            if review.decision == "request_changes" and can_revise:
                continue
            # Druks says what the build waits for. This report has no message of its own.
            await self._report_step("Review")
            if await self._work_gate():
                return

    async def _wait_for_ci(self) -> CiReport:
        """Wait until CI finishes on the PR's head. Return its verdict. Druks moves the
        branch of a build on a blocker when the blocker changes. The wait starts again on a
        head that moved."""
        head_sha = await self._read_head_sha()
        started_at = await self._now()
        while not (ci_report := await self._read_ci(head_sha, started_at)):
            await self.sleep(
                CI_POLL_SECONDS,
                label=(
                    "Waiting for CI. With no checks, it goes on after "
                    f"{CI_REGISTER_SECONDS // 60} minutes."
                ),
                until="check.completed",
            )
        if head_sha == await self._read_head_sha():
            self.journal.add(ci_report)
            return ci_report
        return await self._wait_for_ci()

    @step(retries=3)
    async def _read_head_sha(self) -> str:
        repo = (await self.subject).repo
        github = await Github.get_client(repo)
        return (await github.get_pull_request(repo, self.pr_number))["head"]["sha"]

    @step
    async def _now(self) -> float:
        return time.time()

    # The read runs about once a minute for up to an hour. It rides out a short network
    # error.
    @step(retries=3)
    async def _read_ci(self, head_sha: str, started_at: float) -> CiReport | None:
        """CI's verdict on ``head_sha``, or None while it can still change."""
        repo = (await self.subject).repo
        github = await Github.get_client(repo)
        suites = await github.list_check_suites(repo, head_sha)
        # GitHub creates the first suites of a commit at its push.
        pushed_at = min((suite["created_at"].timestamp() for suite in suites), default=started_at)
        return CiReport.judge(
            head_sha,
            suites,
            await github.list_commit_statuses(repo, head_sha),
            waited=time.time() - pushed_at,
        )

    async def _review_work(self) -> ReviewReport:
        """Hand the pull request to the standalone review and wait for its decision."""
        # The body starts the child run. A replay then gets back the review that it started.
        await PullRequestReview.dispatch(
            repo=(await self.subject).repo, pr_number=self.pr_number, account=self.account
        )
        facts = await self.wait("review.completed", label="Waiting for the review")
        review = ReviewReport.model_validate(facts)
        self.journal.add(review)
        return review

    async def _work_gate(self, refused_merge_state: str | None = None) -> bool:
        """Park for work approval. Return True when the work is done, or False when it
        goes back to implementation. With no approval gate, a PR that is not ready parks,
        and so does a merge that GitHub refused: a person must act first."""
        if (
            self._policy.implementation_approval_gate() == "none"
            and self.journal.is_ready_for_review
            and not refused_merge_state
        ):
            # GitHub merges no draft.
            if self._policy.on_approval == "merge":
                await self._clear_draft()
            return await self._approved_work()
        label = f"Review implementation on GitHub: PR #{self.pr_number}"
        if refused_merge_state:
            reason = MERGE_STATE_REASONS.get(
                refused_merge_state, f"its merge state is {refused_merge_state}"
            )
            label = (
                f"GitHub refused the merge of PR #{self.pr_number}: {reason}. Fix that on "
                "GitHub, then approve the pull request or merge it by hand"
            )
        ci_report = self.journal.latest(CiReport)
        if ci_report.conclusion == "red":
            label = f"{label}. CI on {ci_report.head_sha[:7]} is red"
        if ci_report.conclusion == "unfinished":
            label = (
                f"{label}. CI on {ci_report.head_sha[:7]} did not finish within "
                f"{CI_TTL_SECONDS // 60} minutes"
            )
        decision = await ReviewWork.wait(
            input_request={
                "presentation": "external",
                "label": label,
                "url": f"https://github.com/{(await self.subject).repo}/pull/{self.pr_number}",
            }
        )
        if decision.action == "merged":
            return True
        if decision.action == "approve":
            # A person's approval stands over CI. GitHub merges no draft.
            if self._policy.on_approval == "merge":
                await self._clear_draft()
            return await self._approved_work()
        if decision.action == "request_changes":
            return await self._triage()
        if decision.action == "revise_contract":
            await SoftwareFactory.revise_contract()
        return False

    async def _approved_work(self) -> bool:
        # GitHub announces the merge. The github.pr_closed reaction stores the result.
        if self._policy.on_approval == "merge":
            if await self._wait_for_blocker_merge():
                return await self._triage()
            # The move onto the default branch gives the PR a new head. CI starts again on
            # it. Druks waits for that CI and then asks GitHub to merge. GitHub decides. Red
            # CI that GitHub refuses goes to the implementer, as in the implement loop.
            ci_report = None
            if self.input.base_ticket:
                ci_report = await self._wait_for_ci()
            if await self.declare_merge_intent():
                return True
            if ci_report and ci_report.conclusion == "red":
                return False
            merge_state = await self._read_merge_state()
            # A base that requires an up-to-date branch refuses a PR behind it. Without
            # auto-merge, nothing else updates the branch, so Druks does and asks once more.
            if merge_state == "behind" and await self._update_branch():
                ci_report = await self._wait_for_ci()
                if await self.declare_merge_intent():
                    return True
                if ci_report.conclusion == "red":
                    return False
                merge_state = await self._read_merge_state()
            logger.warning(
                "GitHub did not accept the merge of %s#%s, whose merge state is %s. The work "
                "parks for review again.",
                (await self.subject).repo,
                self.pr_number,
                merge_state,
            )
            return await self._work_gate(refused_merge_state=merge_state)
        await self._clear_draft()
        return True

    @step(retries=3)
    async def _read_merge_state(self) -> str:
        repo = (await self.subject).repo
        github = await Github.get_client(repo)
        return (await github.get_pull_request(repo, self.pr_number))["mergeable_state"]

    async def _update_branch(self) -> bool:
        """Update the PR's branch from its base. Return whether its head moved in time.
        GitHub moves the head after it answers, so a read right away finds the old head and
        the CI that finished on it."""
        head_sha = await self._read_head_sha()
        if not await self._request_branch_update():
            return False
        await self.sleep(
            BRANCH_UPDATE_TTL_SECONDS,
            label="Waiting for GitHub to update the branch",
            until="pr.synchronized",
        )
        return await self._read_head_sha() != head_sha

    @step
    async def _request_branch_update(self) -> bool:
        repo = (await self.subject).repo
        github = await Github.get_client(repo)
        return await github.update_pull_request_branch(repo, self.pr_number)

    async def _wait_for_blocker_merge(self) -> bool:
        """Wait until the branch sits on the default branch. Druks moves it there when the
        blocker merges. A merge before that puts the ticket's change on the blocker's branch.
        Return True when a person asked for changes meanwhile: that review goes to triage,
        as at the gate."""
        if self.input.base_ticket:
            started_at = await self._now()
            while await self._sits_on_a_blocker():
                if await self._now() - started_at > BLOCKER_TTL_SECONDS:
                    raise FatalError(f"{self.input.base_ticket} did not merge in time")
                try:
                    answer = await self.wait(
                        "pr.changed",
                        label="Waiting for its blocker to merge",
                        ttl_seconds=BLOCKER_POLL_SECONDS,
                    )
                except WaitTimeout:
                    continue
                if answer["action"] == "request_changes":
                    self.journal.add(
                        ReviewWork(
                            action="request_changes",
                            reviewer=answer["reviewer"],
                            body=answer["body"],
                        )
                    )
                    return True
        return False

    @step
    async def _sits_on_a_blocker(self) -> bool:
        return bool((await self.subject).base_sha)

    async def _triage(self) -> bool:
        feedback = await SoftwareFactory.triage_human_feedback()
        if feedback.action == HumanFeedbackAction.CHANGE_REQUIRED:
            return False
        if feedback.action == HumanFeedbackAction.CONTRACT_CHANGE_REQUIRED:
            await SoftwareFactory.revise_contract()
            return False
        if feedback.action == HumanFeedbackAction.CLOSE:
            raise FatalError("closed at human triage")
        # NO_CHANGE and QUESTION park the work again.
        return await self._work_gate()

    # Body code, never @step. The agent calls inside memoize themselves and write the
    # journal. A @step skips them on replay, which leaves the journal empty.
    async def implement(self) -> ImplementationOutput:
        delivery = await SoftwareFactory.implement()
        # The implementer found a contradiction in the binding requirements and stopped.
        # The run fails with that reason, which the dashboard then shows.
        if delivery.status == "needs_clarification":
            raise FatalError(f"implementation needs clarification: {delivery.summary}")
        return delivery

    @step
    async def _create_branch(self) -> None:
        """Create the branch on the branch of the blocker that the build starts on, while
        that blocker's PR is open. After its merge the default branch holds its change. A
        PR that closed without a merge leaves the change on no branch that a build can
        take."""
        # GitHub holds the branch. A second create on replay makes a branch with the next
        # number.
        subject = await self.subject
        base = self._base
        if base:
            github = await Github.get_client(subject.repo)
            pull_request = await github.get_pull_request(subject.repo, base["pr_number"])
            if pull_request["merged"]:
                base = None
            elif pull_request["state"] != "open":
                raise FatalError(f"{base['branch']} (#{base['pr_number']}) closed without a merge")
        await subject.create_branch(base=base)

    @step
    async def declare_merge_intent(self) -> bool:
        """Whether GitHub accepted ownership of the merge."""
        repo = (await self.subject).repo
        github = await Github.get_client(repo)
        return await github.merge_when_ready(repo, self.pr_number)

    # The PR comes from the first delivery. Before it, this is None. Rework deliveries
    # reuse the PR. A later delivery with another value must not change this read.
    @property
    def pr_number(self) -> int | None:
        implementations = self.journal.implementations
        return implementations[0].pr_number if implementations else None

    @step
    async def _clear_draft(self) -> None:
        await self.set_pr_draft(draft=False)

    async def request_assignee_review(self) -> None:
        login = self.input.assignee_github_login or self.journal.assignee_github_login
        repo = (await self.subject).repo
        if login:
            try:
                github = await Github.get_client(repo)
                await github.request_pull_request_reviewers(repo, self.pr_number, [login])
            except Exception:  # noqa: BLE001 — a missed ping must not fail the park
                logger.warning(
                    "Could not request review from %s on %s#%s.",
                    login,
                    repo,
                    self.pr_number,
                )

    async def set_pr_draft(self, *, draft: bool) -> None:
        repo = (await self.subject).repo
        try:
            github = await Github.get_client(repo)
            await github.set_pull_request_draft_state(repo, self.pr_number, draft=draft)
        except Exception:  # noqa: BLE001 — a draft merge fails loudly anyway
            logger.warning("Could not set draft=%s on %s#%s.", draft, repo, self.pr_number)


class Profile(Workflow):
    """Profile a repo once, when it joins a project. ``refresh_only`` skips the agent
    and applies the pinned verification to the stored baseline again."""

    subject = ProjectRepo
    workspace_class = RepoWorkspace

    @classmethod
    async def dispatch(cls, project_repo: ProjectRepo, *, refresh_only: bool = False) -> str:
        # The profiler clones with the operator App token. The lookup raises a clear
        # error before the run starts a VM.
        await Github.get()
        return await cls.start(
            subject=project_repo,
            repo_id=project_repo.id,
            refresh_only=refresh_only,
        )

    async def run(self, repo_id: int, refresh_only: bool = False) -> None:
        project_repo = await ProjectRepo.get_or_none(id=repo_id)

        if refresh_only:
            baseline = project_repo.profile.get("baseline") or {}
        else:
            profile = await SoftwareFactory.repo_profiler(repo=project_repo.full_name)
            baseline = profile["baseline"]
            # A purpose that someone typed stays. Someone can save one while the profiler
            # runs. The refresh reads it again.
            await db_session().refresh(project_repo, ["purpose"])
            if not project_repo.purpose:
                project_repo.purpose = profile["purpose"]
            # Someone can disable a skill after the prompt renders. The filter reads the
            # enabled skills again.
            enabled_names = {skill.name for skill in await Skill.list_enabled(db_session())}
            baseline["recommended_skills"] = [
                name for name in baseline["recommended_skills"] if name in enabled_names
            ]

        policy = await RepoPolicy.resolve(project_repo.full_name)
        effective_profile = dict(baseline)
        if policy.verification:
            effective_profile["verification"] = policy.verification.get_commands(
                detected=baseline.get("verification") or {}
            )
        if rig := policy.rig:
            repo = project_repo.full_name
            if not (script := await fetch_file(repo=repo, path=rig.setup)):
                raise AppConfigError(
                    f"{repo} has no {rig.setup} in its default branch. Add the script, or "
                    "remove `rig` from .druks/software_factory/config.yml."
                )
            # The setup script comes from the default branch and stays in the profile. A pull
            # request then cannot change the image of the rig that its own build uses.
            sandbox = {
                "setup": rig.setup,
                "script": script,
                "env": dict(rig.env),
                "machine": rig.machine,
            }
            await Sandbox(**sandbox).build(label=f"{repo}:{rig.setup}")
            effective_profile["rig"] = sandbox
        await project_repo.set_profile(baseline=baseline, effective=effective_profile)

    async def get_prompt_context(self, **context) -> dict:
        return {
            "repo": (await ProjectRepo.get_or_none(id=self.input.repo_id)).full_name,
            "skills_catalog": [
                {"name": skill.name, "description": skill.description}
                for skill in await Skill.list_enabled(db_session())
            ],
            **await super().get_prompt_context(**context),
        }


class ReviewWorkspace(RepoWorkspace):
    """A checkout of the default branch, with room beside it for siblings. The reviewer
    checks out the PR itself. The add_dirs grant needs the directory to exist."""

    github_access = "write"

    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        # The review goes out under the review actor's identity.
        actor = await get_review_actor()
        return [
            SandboxSecret(
                name=actor.service.slug,
                secret_id=(await actor.service.get()).id,
                resources=await get_project_repos(subject.repo),
                host=actor.service.host,
                access=cls.github_access,
            )
        ]

    @classmethod
    async def get_mcp_servers(cls, subject) -> tuple[SandboxMcpServer, ...]:
        actor = await get_review_actor()
        return (
            SandboxMcpServer(
                name=GITHUB_MCP_NAME,
                url=GITHUB_MCP_URL,
                secret_id=(await actor.service.get()).id,
                resources=await get_project_repos(subject.repo),
                access=cls.github_access,
            ),
        )

    @property
    def related_root(self) -> str:
        return get_related_root(self.host.ssh_username)

    async def prepare(self) -> None:
        await self.host.exec(["mkdir", "-p", self.related_root], timeout=10.0)
        await super().prepare()

    def get_agent_run_kwargs(self, **kwargs) -> dict:
        kwargs = super().get_agent_run_kwargs(**kwargs)
        kwargs["add_dirs"] = (self.related_root,)
        return kwargs


class PullRequestReview(Workflow):
    """Review one pull request against a checkout of its repo and the repos around it.
    The reviewer reads, judges, and posts the review itself."""

    subject = PullRequest
    workspace_class = ReviewWorkspace

    @classmethod
    async def dispatch(cls, *, repo: str, pr_number: int, account: Account, note: str = "") -> str:
        """Start a review under the account that asks for it."""
        # The review workspace sets its git author from the operator App, even when a
        # reviewer is connected. The lookup raises a clear error before the run starts a VM.
        await Github.get()
        return await cls.start(
            subject=PullRequest(id=f"{repo}#{pr_number}"), account_id=account.id, note=note
        )

    async def run_multistep(self, note: str = "") -> ReviewReport:
        # The finished event carries this. A build that waits on the review reads it there.
        return await SoftwareFactory.review_pull_request()

    async def get_prompt_context(self, **context) -> dict:
        project_repo = await ProjectRepo.get_for_repo(
            (await self.subject).repo, raise_on_missing=True
        )
        # The reviewer writes on GitHub. The requester goes by their GitHub login there.
        sign_ins = await Github.list_for_account(self.account)
        requested_by = sign_ins[0].row.identity["login"] if sign_ins else self.account.username
        return {
            "siblings": await project_repo.get_siblings(),
            "review_mode": (await get_review_actor()).mode,
            "requested_by": requested_by,
            **await super().get_prompt_context(**context),
        }
