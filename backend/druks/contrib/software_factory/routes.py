import logging
from contextlib import suppress
from typing import Annotated

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
from sqlalchemy import delete, select

from druks.accounts import Account, current_account
from druks.api.exceptions import ToolNotAvailable, agent_error_responses
from druks.contrib.software_factory.app import SoftwareFactory
from druks.contrib.software_factory.constants import RIG_BOX
from druks.contrib.software_factory.enums import Priority, Status
from druks.contrib.software_factory.exceptions import (
    AssigneeNotFound,
    GitHubFailed,
    PrefixTakenError,
    RepoTakenError,
    RepoUnreachable,
    TicketAlreadyMerged,
    TicketBlocked,
    TicketBlocksItself,
    TicketNotFound,
    TicketRepoMismatch,
    TrackerNotConfigured,
    TrackerRefused,
)
from druks.contrib.software_factory.models import Comment, Project, ProjectRepo, Ticket, WorkItem
from druks.contrib.software_factory.schemas import (
    AddProjectRepoRequest,
    AssigneeId,
    CommentRead,
    DashboardItem,
    GitHubReposResponse,
    GitHubRepoSummary,
    NonBlank,
    ProjectRepoSummary,
    ProjectsResponse,
    ProjectSummary,
    TicketDetail,
    TicketEdit,
    TicketTitle,
    WorkItemsHistoryResponse,
)
from druks.contrib.software_factory.workflows import Build, Profile, PullRequestReview
from druks.db import db_session
from druks.services.exceptions import ServiceNotConnectedError, UnknownTicketError
from druks.services.github import Github
from druks.services.github.exceptions import GitHubAppNotInstalledError
from druks.settings import get_settings

logger = logging.getLogger(__name__)


projects_router = APIRouter(prefix="/projects", tags=["projects"])


@projects_router.get("", response_model=ProjectsResponse, response_model_by_alias=True)
async def list_projects() -> ProjectsResponse:
    rows = list(await db_session().scalars(select(Project).order_by(Project.name)))
    sandbox = get_settings().sandbox
    return ProjectsResponse(
        projects=[ProjectSummary.model_validate(p) for p in rows],
        machines=sandbox.list_machine_choices(),
        rig_pin=sandbox.pins.get(RIG_BOX, ""),
    )


@projects_router.post(
    "",
    response_model=ProjectSummary,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(name: Annotated[str, Body(embed=True)]) -> ProjectSummary:
    name = name.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "name is required")
    try:
        project = await Project.create(name=name)
    except PrefixTakenError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    return ProjectSummary.model_validate(project)


# GitHub repo typeahead source. Declared BEFORE the ``/{project_id}``
# routes so FastAPI's order-sensitive matcher doesn't try to parse
# ``github-repos`` as an int project_id.
@projects_router.get(
    "/github-repos",
    response_model=GitHubReposResponse,
    response_model_by_alias=True,
)
async def list_github_repos(
    owner: str | None = Query(
        default=None,
        description=(
            "GitHub owner to filter by. Default: every repo across the "
            "operator App's installations."
        ),
    ),
) -> GitHubReposResponse:
    resolved = (owner or "").strip()
    if resolved:
        owners: tuple[str, ...] = (resolved,)
    else:
        owners = await (await Github.get_app_client()).list_installation_accounts()
        if not owners:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "the operator GitHub App has no installations — install it on your org",
            )
    repos = []
    for account in sorted(owners, key=str.casefold):
        # An owner the App is not installed on has no repos to list.
        with suppress(GitHubAppNotInstalledError):
            repos.extend(await (await Github.get_client(account)).list_repos())
    return GitHubReposResponse(
        repos=[
            GitHubRepoSummary(full_name=r["full_name"], description=r.get("description"))
            for r in repos
        ],
    )


@projects_router.get(
    "/{project_id}",
    response_model=ProjectSummary,
    response_model_by_alias=True,
)
async def get_project(project_id: int) -> ProjectSummary:
    project = await Project.get(project_id)
    if not project:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    return ProjectSummary.model_validate(project)


@projects_router.patch(
    "/{project_id}",
    response_model=ProjectSummary,
    response_model_by_alias=True,
)
async def update_project(
    project_id: int,
    name: str | None = Body(default=None, embed=True),
) -> ProjectSummary:
    project = await Project.get(project_id)
    if not project:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    if name is not None:
        name = name.strip()
        if not name:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "name cannot be empty")
        project.name = name
        await db_session().flush()
    return ProjectSummary.model_validate(project)


@projects_router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: int) -> None:
    """Delete a project and everything it owns. A project's work items are its own
    children, so they go with it — ``work_items.project_id`` is a plain FK, so the
    cascade is an explicit child delete in the same session before the project (and
    its repo ``delete-orphan`` cascade) is deleted."""
    session = db_session()
    project = await Project.get(project_id)
    if not project:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    await session.execute(delete(WorkItem).where(WorkItem.project_id == project_id))
    await session.delete(project)
    await session.flush()


@projects_router.post(
    "/{project_id}/repos",
    response_model=ProjectRepoSummary,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
async def add_project_repo(
    project_id: int,
    body: AddProjectRepoRequest,
) -> ProjectRepoSummary:
    project = await Project.get(project_id)
    if not project:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    full_name = body.full_name.strip()
    if not full_name or "/" not in full_name:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "fullName must be 'owner/name'",
        )
    if registered_repo := await ProjectRepo.get_for_repo(full_name):
        error = RepoTakenError(registered_repo.full_name, registered_repo.project.name)
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))
    repo = await ProjectRepo.create(
        project_id=project.id,
        full_name=full_name,
        purpose=body.purpose,
    )
    try:
        await Profile.dispatch(repo)
    except ServiceNotConnectedError:
        # Registering the repo is metadata and must survive; profiling needs the
        # operator App, so defer it — a later push or a manual profile picks it up.
        logger.info("Registered %s without profiling: GitHub is not connected.", full_name)
    return ProjectRepoSummary.model_validate(repo)


@projects_router.patch(
    "/{project_id}/repos/{repo_id}",
    response_model=ProjectRepoSummary,
    response_model_by_alias=True,
)
async def update_project_repo(
    request: Request,
    project_id: int,
    repo_id: int,
    purpose: str | None = Body(default=None, embed=True),
    rig_machine: str | None = Body(default=None, embed=True, alias="rigMachine"),
    account: Account = Depends(current_account),
) -> ProjectRepoSummary:
    row = await ProjectRepo.get_in_project(project_id=project_id, repo_id=repo_id)
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "repo not found")
    # An empty string is a real value for both: it clears the field.
    if rig_machine is not None:
        # Machines differ in cost, so the choice of one is a signed-in admin's, as the
        # machines of the agent box and of Chat's box are. A key cannot make it.
        if not account.is_admin or request.state.pat:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Only a signed-in admin can change the machine of a rig. Ask an admin of this "
                "installation.",
            )
        sandbox = get_settings().sandbox
        if pin := sandbox.pins.get(RIG_BOX):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"druks.toml pins every rig to the machine {pin!r}. Change the pin there.",
            )
        if rig_machine and rig_machine not in sandbox.machines:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"No machine is named {rig_machine!r}. The machines are: "
                f"{', '.join(sandbox.machines) or 'none'}. Name one of them.",
            )
        row.rig_machine = rig_machine
    if purpose is not None:
        row.purpose = purpose.strip() or None
    await db_session().flush()
    return ProjectRepoSummary.model_validate(row)


@projects_router.post(
    "/{project_id}/repos/{repo_id}/profile",
    response_model=ProjectRepoSummary,
    response_model_by_alias=True,
)
async def profile_project_repo(project_id: int, repo_id: int) -> ProjectRepoSummary:
    row = await ProjectRepo.get_in_project(project_id=project_id, repo_id=repo_id)
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "repo not found")
    # Profile is subject-unique: dispatch() returns the live run when one is already
    # active for this repo, so the route just dispatches and lets the lock dedup.
    await Profile.dispatch(row)
    return ProjectRepoSummary.model_validate(row)


@projects_router.delete(
    "/{project_id}/repos/{repo_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_project_repo(project_id: int, repo_id: int) -> None:
    row = await ProjectRepo.get_in_project(project_id=project_id, repo_id=repo_id)
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "repo not found")
    session = db_session()
    await session.delete(row)
    await session.flush()


work_items_router = APIRouter(prefix="/work-items", tags=["work-items"])

# History endpoint cap. 500 covers months of activity for an active
# operator without risking a runaway payload. Above this we ship the
# most-recent slice and add a "load older" affordance later.
_HISTORY_DEFAULT_LIMIT = 200
_HISTORY_MAX_LIMIT = 500


@work_items_router.get(
    "/history",
    response_model=WorkItemsHistoryResponse,
    response_model_by_alias=True,
)
async def list_work_items_history(
    response: Response,
    limit: int = _HISTORY_DEFAULT_LIMIT,
) -> WorkItemsHistoryResponse:
    response.headers["Cache-Control"] = "no-store"
    clamped = max(1, min(limit, _HISTORY_MAX_LIMIT))
    # Recent history: the PRs GitHub has resolved, its verdict newest first.
    items = [DashboardItem.model_validate(wi) for wi in await WorkItem.list_handoff(limit=clamped)]
    return WorkItemsHistoryResponse(items=items)


@work_items_router.post(
    # A GitHub key, ``owner/repo#12``, has a ``/`` that would end a plain segment.
    "/{ticket:path}/start",
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="start",
    tags=["agent"],
    responses=agent_error_responses(
        TicketNotFound("ENG-9999", "Linear"),
        RepoUnreachable("acme/api"),
        TicketRepoMismatch("ENG-831", "acme/api"),
        TicketBlocked("ENG-831", ["ENG-830"]),
        TicketAlreadyMerged("ENG-831"),
        TrackerRefused("GET /rest/api/3/issue/PROJ-7 -> 401: Unauthorized"),
        TrackerNotConfigured(),
        GitHubFailed("GitHub did not answer. Try again later."),
    ),
)
async def start_work_item(
    ticket: str = Path(
        ...,
        description="The tracker's ticket key, e.g. ENG-831, or owner/repo#12 for GitHub.",
    ),
    repo: str = Body(
        ...,
        embed=True,
        description=(
            "The repository that the pull request goes to, in owner/name form: any "
            "repository that the GitHub App reaches. Ask the person when they did not name it."
        ),
    ),
    account: Account = Depends(current_account),
) -> str:
    """Open the build for a tracker ticket in a repository and return its run id. The
    build reports to the chat that started it when it parks for approval, finishes, or
    fails. A ticket with a build already in flight returns that run, which reports where
    it started. A ticket keeps the repository of its first build. The ticket comes from
    the tracker that the `tracker` setting of the app `software_factory` names: `linear`,
    `jira`, `github` for GitHub Issues, or `druks` for the tickets on this Druks. The
    person chooses the tracker. Linear, Jira, and GitHub are services, and the tracker
    reads no ticket until its service is connected."""
    tracker = await SoftwareFactory.get_tracker()
    if not tracker:
        raise TrackerNotConfigured()
    async with tracker:
        try:
            payload = await tracker.get_ticket(ticket)
        except UnknownTicketError as error:
            raise TicketNotFound(error.key, error.tracker) from error
        except tracker.known_exceptions as error:
            logger.warning("Could not read ticket %s.", ticket, exc_info=True)
            raise TrackerRefused(str(error)) from error
    return await Build.dispatch(ticket=payload, project_repo=await ProjectRepo.get_or_create(repo))


reviews_router = APIRouter(prefix="/reviews")


@reviews_router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="review",
    tags=["agent"],
    responses=agent_error_responses(GitHubFailed("GitHub did not answer. Try again later.")),
)
async def request_review(
    repo: str = Body(
        ...,
        embed=True,
        description=(
            "The repository of the pull request, in owner/name form: any repository that "
            "the GitHub App reaches."
        ),
    ),
    pr_number: int = Body(
        ...,
        embed=True,
        alias="prNumber",
        gt=0,
        description="The pull request number in that repository.",
    ),
    note: str = Body(
        "",
        embed=True,
        description="What the reviewer must pay attention to, in the words of whoever asks.",
    ),
    account: Account = Depends(current_account),
) -> str:
    """Start a pull request review."""
    project_repo = await ProjectRepo.get_or_create(repo)
    return await PullRequestReview.dispatch(
        repo=project_repo.full_name, pr_number=pr_number, account=account, note=note
    )


async def require_board() -> None:
    settings = await SoftwareFactory.settings()
    if settings.tracker == "druks":
        return
    raise ToolNotAvailable(
        f"The ticket board is off: the tracker is {settings.tracker}. Board tools apply only "
        "to the druks tracker. Use that tracker for the ticket."
    )


tickets_router = APIRouter(
    prefix="/tickets", tags=["tickets"], dependencies=[Depends(require_board)]
)


async def require_ticket(identifier: str) -> Ticket:
    if ticket := await Ticket.get_for_identifier(identifier):
        return ticket
    raise TicketNotFound(identifier, "druks")


async def require_assignee(account_id: str | None) -> str | None:
    """The id as given, once it names a real account. The column is RESTRICT, so an
    unknown id would surface as a write failure rather than an answer."""
    if account_id and not await Account.get_or_none(id=account_id):
        raise AssigneeNotFound(account_id)
    return account_id


@tickets_router.post(
    "",
    response_model=TicketDetail,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_ticket",
    tags=["agent"],
    responses=agent_error_responses(
        AssigneeNotFound("ops@example.com"),
        GitHubFailed("GitHub did not answer. Try again later."),
    ),
)
async def create_ticket(
    title: Annotated[TicketTitle, Body(embed=True)],
    repo: Annotated[
        str,
        Body(
            embed=True,
            description=(
                "the repo this ticket's PR will target, as owner/name: any repo that the "
                "GitHub App reaches"
            ),
        ),
    ],
    description: Annotated[str, Body(embed=True)] = "",
    status: Annotated[Status, Body(embed=True)] = Status.BACKLOG,
    priority: Annotated[Priority, Body(embed=True)] = Priority.NONE,
    assignee_id: Annotated[AssigneeId, Body(embed=True)] = None,
    account: Account = Depends(current_account),
) -> Ticket:
    """Create a ticket. Creating it in Ready for Agent opens a build."""
    return await Ticket.create(
        project_repo=await ProjectRepo.get_or_create(repo),
        title=title,
        description=description,
        status=status,
        priority=priority,
        assignee_id=await require_assignee(assignee_id),
        creator_id=account.id,
    )


@tickets_router.get(
    "/{identifier}",
    response_model=TicketDetail,
    response_model_by_alias=True,
    operation_id="get_ticket",
    tags=["agent"],
    responses=agent_error_responses(TicketNotFound("ACM-1", "druks")),
)
async def get_ticket(identifier: str) -> Ticket:
    """Read a board ticket such as ACM-1 with its comments."""
    return await require_ticket(identifier)


@tickets_router.patch(
    "/{identifier}",
    response_model=TicketDetail,
    response_model_by_alias=True,
    operation_id="update_ticket",
    tags=["agent"],
    responses=agent_error_responses(
        TicketNotFound("ACM-1", "druks"),
        AssigneeNotFound("ops@example.com"),
        TicketBlocksItself("ACM-1"),
        GitHubFailed("GitHub did not answer. Try again later."),
    ),
)
async def update_ticket(identifier: str, edit: TicketEdit) -> Ticket:
    """Edit a ticket's title, description, priority, assignee, repo, or blockers.
    ``blocked_by`` replaces the blockers that the ticket has."""
    ticket = await require_ticket(identifier)
    if edit.repo:
        ticket.project_repo = await ProjectRepo.get_or_create(edit.repo)
    if edit.title:
        ticket.title = edit.title
    # An empty description is one the operator cleared.
    if edit.description is not None:
        ticket.description = edit.description
    if edit.priority:
        ticket.priority = edit.priority
    if "assignee_id" in edit.model_fields_set:
        ticket.assignee_id = await require_assignee(edit.assignee_id)
    await ticket.save()
    # An empty set is one that clears the blockers.
    if edit.blocked_by is not None:
        await ticket.replace_blockers([await require_ticket(key) for key in edit.blocked_by])
    return ticket


@tickets_router.post(
    "/{identifier}/status",
    response_model=TicketDetail,
    response_model_by_alias=True,
    operation_id="set_status",
    tags=["agent"],
    responses=agent_error_responses(TicketNotFound("ACM-1", "druks")),
)
async def set_status(identifier: str, status: Annotated[Status, Body(embed=True)]) -> Ticket:
    """Move a ticket. Ready for Agent opens a build."""
    ticket = await require_ticket(identifier)
    await ticket.transition(status)
    return ticket


@tickets_router.post(
    "/{identifier}/comments",
    response_model=CommentRead,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    operation_id="add_comment",
    tags=["agent"],
    responses=agent_error_responses(TicketNotFound("ACM-1", "druks")),
)
async def add_comment(
    identifier: str,
    body: Annotated[NonBlank, Body(embed=True)],
    account: Account = Depends(current_account),
) -> Comment:
    """Append a comment to a ticket as the calling account."""
    ticket = await require_ticket(identifier)
    return await ticket.add_comment(author=account, body=body)
