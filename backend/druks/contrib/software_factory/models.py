import logging
from contextlib import suppress
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from githubkit.exception import RequestError, RequestFailed
from sqlalchemy import ForeignKey, Index, String, func, select
from sqlalchemy.dialects.postgresql import CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, selectinload

from druks.accounts import Account
from druks.contrib.software_factory.constants import RIG_BOX
from druks.contrib.software_factory.contracts import ReviewWork
from druks.contrib.software_factory.enums import Priority, Resolution, Status
from druks.contrib.software_factory.exceptions import (
    GitHubFailed,
    PrefixTakenError,
    RepoUnreachable,
    TicketBlocksItself,
    TicketNotRoutable,
)
from druks.contrib.software_factory.policy import RepoPolicy
from druks.contrib.software_factory.schemas import ProjectRepoSummary, WorkItemSummary
from druks.contrib.software_factory.ticketing.enums import TicketStatus
from druks.db import StoredSubject, atomic, db_session
from druks.exceptions import NoMachineFitsError
from druks.models import Base
from druks.services.github import Github
from druks.services.github.exceptions import GitHubAppNotInstalledError
from druks.services.tickets import TicketTransitioned
from druks.settings import get_settings
from druks.workflows import FatalError

logger = logging.getLogger(__name__)


def derive_prefix(name: str, taken: set[str]) -> str:
    """The name's first two letters and one later letter, the first such prefix
    not in use. A two-letter name is its own prefix."""
    letters = "".join(char for char in name.upper() if char.isascii() and char.isalpha())
    for candidate in [letters[:2] + extra for extra in letters[2:]] or [letters]:
        if len(candidate) >= 2 and candidate not in taken:
            return candidate
    raise PrefixTakenError(name)


# The WorkItem.update() sentinel. A field left at _KEEP stays unchanged, and None
# clears a nullable column.
_KEEP: Any = object()


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    # The ticket identifier namespace, like Linear's team key.
    prefix: Mapped[str] = mapped_column(String(6), unique=True)
    # Bumped inside the UPDATE that mints an identifier and never decremented,
    # so a deleted ticket's number is never handed out again.
    ticket_seq: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    repos: Mapped[list["ProjectRepo"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    @classmethod
    async def create(cls, *, name: str) -> "Project":
        session = db_session()
        taken = set(await session.scalars(select(cls.prefix)))
        # repos=[] loads the collection empty. A summary read after flush needs no query.
        project = cls(name=name, prefix=derive_prefix(name, taken), repos=[])
        session.add(project)
        await session.flush()
        return project

    @classmethod
    async def get(cls, project_id: int) -> "Project | None":
        return await db_session().get(cls, project_id)

    @classmethod
    async def get_for_repo(cls, full_name: str) -> "Project | None":
        """The project that owns ``full_name``, for example ``clawhaven/acme-app``."""
        statement = (
            select(cls)
            .join(ProjectRepo, ProjectRepo.project_id == cls.id)
            .where(func.lower(ProjectRepo.full_name) == full_name.lower())
            .limit(1)
        )
        return (await db_session().scalars(statement)).first()

    @classmethod
    async def list_all(cls) -> list["Project"]:
        return list(await db_session().scalars(select(cls).order_by(cls.name)))

    @classmethod
    async def mint_identifier(cls, project_id: int) -> str:
        """The next number in the project's sequence as ``PREFIX-n``. One UPDATE
        ... RETURNING, so concurrent creates queue instead of colliding."""
        statement = (
            sa.update(cls)
            .where(cls.id == project_id)
            .values(ticket_seq=cls.ticket_seq + 1)
            .returning(cls.prefix, cls.ticket_seq)
            .execution_options(synchronize_session=False)
        )
        prefix, number = (await db_session().execute(statement)).one()
        return f"{prefix}-{number}"


class ProjectRepo(StoredSubject):
    __tablename__ = "project_repos"
    __table_args__ = (Index("project_repos_project_idx", "project_id"),)

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
    )
    # GitHub ignores case in owner/name, so a lookup and the unique key do too.
    full_name: Mapped[str] = mapped_column(CITEXT, unique=True)
    # A Profile run clones the default branch.
    ref = None
    # One line on what the repo owns. Build and review prompts list it beside the repo name.
    purpose: Mapped[str | None]
    profile: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # The name of the machine that the operator chose for the repo's rig. Empty lets the
    # rig's size pick the machine.
    rig_machine: Mapped[str] = mapped_column(default="", server_default=sa.text("''"))

    project: Mapped[Project] = relationship(back_populates="repos", lazy="joined")

    @property
    def repo(self) -> str:
        return self.full_name

    @classmethod
    async def create(cls, **fields: object) -> "ProjectRepo":
        """A saved repo. The work items of the repo that point at another project move
        to its project."""
        project_repo = await super().create(**fields)
        await db_session().execute(
            sa.update(WorkItem)
            .where(
                func.lower(WorkItem.repo) == project_repo.full_name.lower(),
                WorkItem.project_id != project_repo.project_id,
            )
            .values(project_id=project_repo.project_id)
        )
        return project_repo

    @classmethod
    async def get_or_create(cls, full_name: str) -> "ProjectRepo":
        """The project repo of ``full_name``. The first use of a repo registers it, as the
        Projects page does: the repo joins the project of its own name, and its profile
        starts. A repo that the GitHub App cannot reach raises ``RepoUnreachable``, and a
        failed read at GitHub raises ``GitHubFailed``."""
        from druks.contrib.software_factory.workflows import Profile

        if project_repo := await cls.get_for_repo(full_name):
            return project_repo
        name = full_name.partition("/")[2]
        # With no name after the owner, GitHub answers for the owner's account.
        if not name:
            raise RepoUnreachable(full_name)
        try:
            await (await Github.get_app_client()).get_installation(full_name)
        except GitHubAppNotInstalledError as error:
            raise RepoUnreachable(full_name) from error
        except RequestFailed as error:
            raise GitHubFailed(
                f"GitHub answered with the status {error.response.status_code}."
            ) from error
        except RequestError as error:
            raise GitHubFailed("GitHub did not answer. Try again later.") from error
        project = await db_session().scalar(select(Project).where(Project.name == name))
        if not project:
            project = await Project.create(name=name)
        project_repo = await cls.create(project=project, full_name=full_name)
        await Profile.dispatch(project_repo)
        return project_repo

    @classmethod
    async def list_all(cls) -> list["ProjectRepo"]:
        statement = select(cls).join(Project).order_by(Project.name, cls.full_name)
        return list(await db_session().scalars(statement))

    @classmethod
    async def get_in_project(cls, *, project_id: int, repo_id: int) -> "ProjectRepo | None":
        # For the nested /projects/{project_id}/repos/{repo_id} routes. A repo under the
        # wrong project is a miss, not a hit to reject.
        statement = select(cls).where(cls.id == repo_id, cls.project_id == project_id).limit(1)
        return (await db_session().scalars(statement)).first()

    def __str__(self) -> str:
        return self.full_name

    def get_summary(self) -> "ProjectRepoSummary":
        return ProjectRepoSummary.model_validate(self)

    @classmethod
    async def list_summaries(cls, account_id: str | None) -> list["ProjectRepoSummary"]:
        # A repo is registered, not transient, so the board shows all of them by name.
        statement = select(cls).order_by(cls.full_name)
        return [
            project_repo.get_summary() for project_repo in await db_session().scalars(statement)
        ]

    async def get_siblings(self) -> list["ProjectRepo"]:
        # A fresh query, not ``self.project.repos``: the loaded collection goes
        # stale when a repo is registered through its FK in the same session.
        statement = select(ProjectRepo).where(
            ProjectRepo.project_id == self.project_id,
            ProjectRepo.full_name != self.full_name,
        )
        return list(await db_session().scalars(statement))

    @property
    def effective_profile(self) -> dict[str, Any]:
        # The profile is {} until the repo profiler runs. That is a normal state.
        return self.profile.get("effective") or {}

    def get_rig_machine(self) -> str:
        """The name of the machine of the repo's rig. Empty with no machines. Raises
        ``NoMachineFitsError`` when no machine fits the rig's size."""
        rig = self.effective_profile["rig"]
        return get_settings().sandbox.get_machine_name(
            RIG_BOX, cpu=rig.get("cpu"), memory_gb=rig.get("memory_gb"), choice=self.rig_machine
        )

    @property
    def resolved_rig_machine(self) -> str:
        """The name of the machine that the repo's rig runs on. Empty with no rig, with no
        machines declared, or with no machine that fits the rig's size."""
        if self.effective_profile.get("rig"):
            with suppress(NoMachineFitsError):
                return self.get_rig_machine()
        return ""

    async def set_profile(self, *, baseline: dict[str, Any], effective: dict[str, Any]) -> None:
        self.profile = {"baseline": baseline, "effective": effective}
        await db_session().flush()

    @classmethod
    async def get_for_name(cls, name: str) -> "ProjectRepo | None":
        """Match a ticket signal to a repo. A bare name matches the slug after the last
        ``/`` without regard to case. A full ``owner/name`` matches exactly."""
        target = name.strip().lower()
        if not target:
            return
        if "/" in target:
            return await cls.get_for_repo(target)
        # ``iendswith`` escapes ``%`` and ``_`` so a wildcard-shaped name matches the
        # literal slug, not a different registered repo.
        statement = (
            select(cls).where(cls.full_name.iendswith(f"/{target}", autoescape=True)).limit(1)
        )
        return (await db_session().scalars(statement)).first()

    @classmethod
    async def get_for_repo(
        cls, full_name: str, *, raise_on_missing: bool = False
    ) -> "ProjectRepo | None":
        statement = select(cls).where(func.lower(cls.full_name) == full_name.lower()).limit(1)
        project_repo = (await db_session().scalars(statement)).first()
        if raise_on_missing and not project_repo:
            # A rename or a GitHub transfer can leave a run with an old repo name.
            # Fail with that reason, not with an unclear NoneType error.
            raise FatalError(
                f"{full_name!r} is not a registered project repo. If the repo was "
                "renamed or transferred, register it again under its current name."
            )
        return project_repo

    @classmethod
    async def lookup(cls, ticket: dict) -> "ProjectRepo":
        """The PR target repo for the routing signals of a ticket: each label first, then
        the project name. A GitHub issue's repo arrives as its project, and a Jira project
        can name a repo; a Linear project is an achievement and names none. A ticket
        whose signals name no repo raises ``TicketNotRoutable``."""
        for name in (*ticket["labels"], ticket["project_name"]):
            if name:
                row = await cls.get_for_name(name)
                if row:
                    return row
        raise TicketNotRoutable(ticket["identifier"])


class WorkItem(StoredSubject):
    __tablename__ = "work_items"
    __table_args__ = (
        Index("work_items_repo_idx", "repo", "pr_number"),
        # One WorkItem per ticket in the remote tracker. ``source`` is part of the key,
        # so Linear "ABC-1" and Jira "ABC-1" do not collide.
        Index("work_items_ticket_unique", "source", "ticket_key", unique=True),
        Index("work_items_project_idx", "project_id"),
        Index("work_items_resolved_idx", "resolved_at"),
    )

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"),
    )
    project: Mapped[Project] = relationship(lazy="joined")
    # The tracker of the ticket: ``linear``, ``github``, ``jira``, or ``druks``.
    source: Mapped[str] = mapped_column(default="github")
    title: Mapped[str] = mapped_column(default="")
    # The issue key in the source, for example ``ACME-270``, ``owner/repo#42``, or ``JIRA-123``.
    # The Linear GraphQL API accepts this key wherever it accepts the UUID.
    ticket_key: Mapped[str]
    ticket_url: Mapped[str | None]
    # The PR target repo. A project can hold many repos, but a work item targets one.
    repo: Mapped[str]
    pr_number: Mapped[int | None]
    # None until the implement phase creates the PR branch.
    branch: Mapped[str | None]
    # The blocker's PR that this branch follows, and the commit that this branch sits on.
    # Both are None for a branch on the default branch.
    base_pr_number: Mapped[int | None]
    base_sha: Mapped[str | None]
    # GitHub's verdict on the PR, or "cancelled" after an operator cancel. None while
    # the work is open.
    resolution: Mapped[str | None] = mapped_column(default=None)
    # The time of the GitHub verdict, or of the cancel reaction.
    resolved_at: Mapped[datetime | None] = mapped_column(default=None)

    @property
    def ref(self) -> str | None:
        return self.branch

    @property
    def has_open_pr(self) -> bool:
        return bool(self.pr_number and not self.resolution)

    def __str__(self) -> str:
        return f"{self.ticket_key} {self.title}".strip()

    def get_summary(self) -> WorkItemSummary:
        return WorkItemSummary.model_validate(self)

    @classmethod
    async def list_summaries(cls, account_id: str | None) -> list[WorkItemSummary]:
        # The run state colors a row but never decides whether the row shows. The 500
        # most recent rows cover the board.
        statement = (
            select(cls).where(cls.resolution.is_(None)).order_by(cls.updated_at.desc()).limit(500)
        )
        return [item.get_summary() for item in await db_session().scalars(statement)]

    @classmethod
    async def get_for_pr(cls, *, repo: str, pr_number: int) -> "WorkItem | None":
        statement = (
            select(cls)
            .where(func.lower(cls.repo) == repo.lower(), cls.pr_number == pr_number)
            .order_by(cls.updated_at.desc())
            .limit(1)
        )
        return (await db_session().scalars(statement)).first()

    @classmethod
    async def get_for_branch(cls, *, repo: str, branch: str) -> "WorkItem | None":
        statement = (
            select(cls)
            .where(func.lower(cls.repo) == repo.lower(), cls.branch == branch)
            .order_by(cls.updated_at.desc())
            .limit(1)
        )
        return (await db_session().scalars(statement)).first()

    @classmethod
    async def list_built_on(cls, *, repo: str, pr_number: int) -> list["WorkItem"]:
        """The open work items whose branch follows the PR of a blocker."""
        statement = select(cls).where(
            func.lower(cls.repo) == repo.lower(),
            cls.base_pr_number == pr_number,
            cls.resolution.is_(None),
        )
        return list(await db_session().scalars(statement))

    async def create_branch(self, *, base: dict | None = None) -> None:
        """Create the attempt's branch, so the implementer starts on it and the
        ``github.pr_opened`` webhook finds this item. A name GitHub holds gets a number. ``base``
        is the open PR of the blocker that the ticket builds on: its ``branch`` and its
        ``pr_number``."""
        stem = f"agent/{self.ticket_key}"
        if self.source == "github":
            # A GitHub ticket key is ``owner/repo#42``.
            stem = f"agent/issue-{self.ticket_key.rsplit('#', 1)[1]}"
        github = await Github.get_client(self.repo)
        branch, number = stem, 1
        while await github.has_branch(self.repo, branch):
            number += 1
            branch = f"{stem}-{number}"
        if base:
            base_sha = await github.create_branch(self.repo, branch, base=base["branch"])
            await self.update(branch=branch, base_pr_number=base["pr_number"], base_sha=base_sha)
        else:
            await github.create_branch(self.repo, branch)
            await self.update(branch=branch)

    async def start_attempt(self) -> None:
        self.branch = None
        self.base_pr_number = None
        self.base_sha = None
        self.pr_number = None
        self.resolution = None
        self.resolved_at = None
        await db_session().flush()

    async def resolve(self, resolution: Resolution, *, at: datetime) -> None:
        """End the attempt and do what its resolution requires. Only GitHub's verdict is
        announced. The cancel route already records an operator's cancel."""
        from druks.contrib.software_factory.workflows import Build

        async with atomic():
            self.resolution = resolution
            self.resolved_at = at
            await db_session().flush()
            if resolution in (Resolution.MERGED, Resolution.CLOSED):
                await self.announce(resolution, repo=self.repo, pr_number=self.pr_number)
        if resolution == Resolution.MERGED:
            if (await self.get_status(workflow=Build)).is_parked:
                await ReviewWork.answer(self, workflow=Build, action="merged")
            await self.set_ticket_status(TicketStatus.DONE)
        if resolution == Resolution.CLOSED:
            # Branch cleanup is best effort, and a failure must not block the ticket's move.
            await Build.cancel(self, failure="pr closed without merge")
            await db_session().flush()
            try:
                if (await RepoPolicy.resolve(self.repo)).delete_branch:
                    github = await Github.get_client(self.repo)
                    await github.delete_branch(self.repo, self.branch)
            except Exception:  # noqa: BLE001 — cleanup only
                logger.warning("Skipped branch cleanup for %s.", self.repo, exc_info=True)
        # The attempt ended, not the ticket, so the ticket goes back to its resting status.
        if resolution in (Resolution.CLOSED, Resolution.CANCELLED):
            await self.release_ticket()

    @classmethod
    async def get_for_ticket_key(
        cls,
        *,
        source: str,
        ticket_key: str,
    ) -> "WorkItem | None":
        statement = select(cls).where(cls.source == source, cls.ticket_key == ticket_key).limit(1)
        return (await db_session().scalars(statement)).first()

    @classmethod
    async def list_recent(cls, *, limit: int = 50, offset: int = 0) -> list["WorkItem"]:
        statement = select(cls).order_by(cls.updated_at.desc()).limit(limit).offset(offset)
        return list(await db_session().scalars(statement))

    @classmethod
    async def list_handoff(cls, *, limit: int = 10) -> list["WorkItem"]:
        statement = (
            select(cls)
            .where(cls.resolved_at.is_not(None))
            .order_by(cls.resolved_at.desc())
            .limit(limit)
        )
        return list(await db_session().scalars(statement))

    async def release_ticket(self) -> None:
        # Import cycle: the app imports this module through ticketing/druks.py.
        import druks.contrib.software_factory.app as software_factory_app

        if tracker := await software_factory_app.SoftwareFactory.get_tracker(self.source):
            async with tracker:
                try:
                    await tracker.release(self.ticket_key)
                except (ValueError, *tracker.known_exceptions):
                    logger.warning(
                        "Could not release %s ticket %s.",
                        self.source,
                        self.ticket_key,
                        exc_info=True,
                    )

    async def set_ticket_status(self, status: TicketStatus) -> None:
        # Import cycle: the app imports this module through ticketing/druks.py.
        import druks.contrib.software_factory.app as software_factory_app

        # A github item, a source that is no longer selected, or missing credentials
        # has no tracker, so nothing syncs.
        if tracker := await software_factory_app.SoftwareFactory.get_tracker(self.source):
            async with tracker:
                try:
                    await tracker.set_status(self.ticket_key, status)
                except (ValueError, *tracker.known_exceptions):
                    logger.warning(
                        "Could not sync %s ticket %s to %s.",
                        self.source,
                        self.ticket_key,
                        status.value,
                        exc_info=True,
                    )

    async def update(
        self,
        *,
        title: str = _KEEP,
        ticket_url: str | None = _KEEP,
        pr_number: int | None = _KEEP,
        branch: str | None = _KEEP,
        base_pr_number: int | None = _KEEP,
        base_sha: str | None = _KEEP,
        project_id: int = _KEEP,
    ) -> None:
        if title is not _KEEP:
            self.title = title
        if ticket_url is not _KEEP:
            self.ticket_url = ticket_url
        if pr_number is not _KEEP:
            self.pr_number = pr_number
        if branch is not _KEEP:
            self.branch = branch
        if base_pr_number is not _KEEP:
            self.base_pr_number = base_pr_number
        if base_sha is not _KEEP:
            self.base_sha = base_sha
        if project_id is not _KEEP:
            self.project_id = project_id
        await db_session().flush()


class Comment(Base):
    __tablename__ = "ticket_comments"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"))
    author_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    author: Mapped[Account] = relationship(lazy="joined")
    body: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)


# Each row says that the blocker must be done before the ticket can build.
ticket_blockers = sa.Table(
    "ticket_blockers",
    Base.metadata,
    sa.Column("ticket_id", ForeignKey("tickets.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("blocker_id", ForeignKey("tickets.id", ondelete="CASCADE"), primary_key=True),
)


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    identifier: Mapped[str] = mapped_column(unique=True)
    title: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    # String columns, never PG enums. A new status then needs no ALTER TYPE.
    status: Mapped[str] = mapped_column(default=Status.BACKLOG)
    priority: Mapped[str] = mapped_column(default=Priority.NONE)
    repo_id: Mapped[int] = mapped_column(ForeignKey("project_repos.id", ondelete="CASCADE"))
    project_repo: Mapped[ProjectRepo] = relationship(lazy="joined")
    assignee_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    creator_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    comments: Mapped[list[Comment]] = relationship(
        order_by=[Comment.created_at, Comment.id], lazy="raise"
    )
    blocked_by: Mapped[list["Ticket"]] = relationship(
        secondary=ticket_blockers,
        primaryjoin=id == ticket_blockers.c.ticket_id,
        secondaryjoin=id == ticket_blockers.c.blocker_id,
        back_populates="blocking",
        order_by=id,
        lazy="raise",
    )
    blocking: Mapped[list["Ticket"]] = relationship(
        secondary=ticket_blockers,
        primaryjoin=id == ticket_blockers.c.blocker_id,
        secondaryjoin=id == ticket_blockers.c.ticket_id,
        back_populates="blocked_by",
        order_by=id,
        lazy="raise",
    )

    @classmethod
    async def create(
        cls,
        *,
        project_repo: ProjectRepo,
        title: str,
        description: str = "",
        status: Status = Status.BACKLOG,
        priority: Priority = Priority.NONE,
        assignee_id: str | None = None,
        creator_id: str | None = None,
    ) -> "Ticket":
        async with atomic():
            # Empty collections load empty. A read after flush needs no query.
            ticket = cls(
                identifier=await Project.mint_identifier(project_repo.project_id),
                project_repo=project_repo,
                title=title,
                description=description,
                status=status,
                priority=priority,
                assignee_id=assignee_id,
                creator_id=creator_id,
                comments=[],
                blocked_by=[],
                blocking=[],
            )
            session = db_session()
            session.add(ticket)
            await session.flush()
            # Creating in Ready for Agent is the same trigger as moving into it.
            if status == Status.READY_FOR_AGENT:
                await ticket._emit_transitioned()
        return ticket

    @classmethod
    async def get_for_identifier(cls, identifier: str) -> "Ticket | None":
        statement = (
            select(cls)
            .where(cls.identifier == identifier)
            .options(
                selectinload(cls.comments),
                selectinload(cls.blocked_by),
                selectinload(cls.blocking),
            )
        )
        return (await db_session().scalars(statement)).first()

    @classmethod
    async def list_matching(
        cls,
        *,
        status: Status | None = None,
        priority: Priority | None = None,
        assignee: str = "",
        creator: str = "",
        project_id: int | None = None,
        repo_id: int | None = None,
        updated_since: datetime | None = None,
    ) -> list["Ticket"]:
        statement = select(cls)
        if status:
            statement = statement.where(cls.status == status)
        if priority:
            statement = statement.where(cls.priority == priority)
        if assignee == "none":
            statement = statement.where(cls.assignee_id.is_(None))
        elif assignee:
            statement = statement.where(cls.assignee_id == assignee)
        if creator:
            statement = statement.where(cls.creator_id == creator)
        if repo_id:
            statement = statement.where(cls.repo_id == repo_id)
        elif project_id:
            statement = statement.where(
                cls.repo_id.in_(select(ProjectRepo.id).where(ProjectRepo.project_id == project_id))
            )
        if updated_since:
            statement = statement.where(cls.updated_at >= updated_since)
        statement = statement.order_by(cls.updated_at.desc(), cls.id.desc())
        return list(await db_session().scalars(statement))

    async def save(self) -> None:
        self.updated_at = Base.utc_now()
        await db_session().flush()

    async def transition(self, status: Status) -> None:
        """Write the status and tell the funnel. A repeat is a no-op, so it never
        opens a second build."""
        if self.status != status:
            async with atomic():
                self.status = status
                await self.save()
                await self._emit_transitioned()

    async def replace_blockers(self, blockers: list["Ticket"]) -> None:
        """Write the blockers and tell the funnel. A ticket that waits at Ready for Agent
        builds when the edit leaves it no open blocker."""
        if self in blockers:
            raise TicketBlocksItself(self.identifier)
        async with atomic():
            self.blocked_by = sorted(blockers, key=lambda blocker: blocker.id)
            await self.save()
            if self.status == Status.READY_FOR_AGENT:
                await self._emit_transitioned()

    async def _emit_transitioned(self) -> None:
        await TicketTransitioned(**await self.to_tracker_ticket(), team=None).publish()

    async def to_tracker_ticket(self) -> dict:
        """The ticket in the shape of a ``ticket.transitioned`` event, with no team."""
        assignee = await Account.get_or_none(id=self.assignee_id) if self.assignee_id else None
        return {
            "source": "druks",
            "ticket_id": str(self.id),
            "identifier": self.identifier,
            # The display label, the way Linear and Jira publish state names.
            "status": Status(self.status).label,
            "title": self.title,
            "url": f"/software_factory/tickets/{self.identifier}",
            "project_name": self.project_repo.full_name,
            "labels": [],
            "actor_id": None,
            "assignee_id": self.assignee_id,
            "assignee_email": assignee.username if assignee else None,
            "assignee_name": assignee.username if assignee else None,
        }

    async def add_comment(self, *, author: Account, body: str) -> Comment:
        comment = Comment(author=author, body=body)
        self.comments.append(comment)
        await db_session().flush()
        return comment
