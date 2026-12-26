from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import connect_service
from druks.accounts.models import Account
from druks.contrib.software_factory import subscribers  # noqa: F401 (the import registers them)
from druks.contrib.software_factory.app import SoftwareFactory
from druks.contrib.software_factory.contracts import ReviewWork
from druks.contrib.software_factory.enums import Resolution, Status
from druks.contrib.software_factory.exceptions import (
    TicketAlreadyMerged,
    TicketBlocked,
    TicketRepoMismatch,
)
from druks.contrib.software_factory.models import Project, ProjectRepo, Ticket, WorkItem
from druks.contrib.software_factory.tasks import follow_blocker
from druks.contrib.software_factory.ticketing.base import Tracker
from druks.contrib.software_factory.workflows import Build
from druks.events.models import Event
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.github.client import GITHUB_AUTHORITY
from druks.services.github.exceptions import GitHubRebaseError
from druks.signals import publish
from druks.testing import seed_run
from sqlalchemy import select

from software_factory.factories import make_test_work_item, seed_build_run


async def _connect_github() -> None:
    await connect_service(
        "github",
        identity={"app_id": "1", "slug": "druks-operator"},
        secrets={"private_key": "operator-pem", "webhook_secret": "hook-secret"},
    )


def _ticket(item, **overrides) -> dict:
    ticket = {
        "source": item.source,
        "identifier": item.ticket_key,
        "status": "Ready",
        "title": item.title,
        "url": f"https://tracker.test/{item.ticket_key}",
        "project_name": "r",
        "labels": [],
        "actor_id": None,
        "assignee_id": None,
        "assignee_email": None,
        "assignee_name": None,
    }
    ticket.update(overrides)
    return ticket


async def _dispatch(item) -> str:
    return await Build.dispatch(
        ticket=_ticket(item), project_repo=await ProjectRepo.get(full_name=item.repo)
    )


async def test_dispatch_leaves_the_item_alone(druks_db, monkeypatch) -> None:
    """A dispatch that starts the build changes nothing else. The scheduled reaction
    clears the previous attempt (test_lane_reactions)."""
    await _connect_github()
    await seed_run(druks_db, kind=Build.kind, run_id="run-old")
    await seed_run(druks_db, kind=Build.kind, run_id="run-new")
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-2")
    await item.update(pr_number=7, branch="agent/old")
    await item.resolve(Resolution.CLOSED, at=datetime.now(UTC))

    async def fake_start(cls, **kwargs):
        return "run-new"

    monkeypatch.setattr(Build, "start", classmethod(fake_start))
    await _dispatch(item)

    assert item.pr_number == 7
    assert item.branch == "agent/old"
    assert item.resolution == "closed"


async def test_dispatch_announces_and_refuses_without_github(druks_db, monkeypatch) -> None:
    """Without the GitHub identity, dispatch keeps and announces the reason, and starts
    nothing. An open item keeps its PR."""
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-8")
    await item.update(pr_number=7, branch="agent/ACME-8")
    started = []

    async def fake_start(cls, **kwargs):
        started.append(kwargs)
        return "run-x"

    monkeypatch.setattr(Build, "start", classmethod(fake_start))

    with pytest.raises(ServiceNotConnectedError):
        await _dispatch(item)

    assert not started
    events = list(await druks_db.scalars(select(Event)))
    assert len(events) == 1
    assert events[0].type == "build.rejected"
    assert events[0].app == "software_factory"
    assert events[0].subject_id == str(item.id)
    assert "not connected" in events[0].payload["reason"]
    assert "run" not in events[0].payload
    assert item.refusal == events[0].payload["reason"]
    assert (item.pr_number, item.branch) == (7, "agent/ACME-8")


@pytest.mark.parametrize(
    ("resolution", "attempt"),
    [
        # Nobody closed the PR of a cancelled item, so its merge still settles the item.
        (Resolution.CANCELLED, (7, "agent/ACME-11", 6, "abc")),
        (Resolution.CLOSED, (None, None, None, None)),
    ],
)
async def test_a_refused_dispatch_opens_a_resolved_item_again(
    druks_db, resolution, attempt
) -> None:
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-11")
    await item.update(pr_number=7, branch="agent/ACME-11", base_pr_number=6, base_sha="abc")
    await item.resolve(resolution, at=datetime.now(UTC))

    with pytest.raises(ServiceNotConnectedError):
        await _dispatch(item)

    assert (item.resolution, item.resolved_at) == (None, None)
    assert (item.pr_number, item.branch, item.base_pr_number, item.base_sha) == attempt
    druks_db.expunge_all()
    assert str(item.id) in {summary.id for summary in await WorkItem.list_summaries(None)}


async def test_the_tracker_funnel_swallows_the_missing_identity(druks_db, monkeypatch) -> None:
    """End to end through publish: a ticket transition on an unconnected appliance
    raises nothing, so the webhook never goes into redelivery."""
    settings = await SoftwareFactory.settings()
    item = await make_test_work_item(
        repo="o/r", title="t", ticket_key="ACME-9", source=settings.tracker
    )
    started = []

    async def fake_start(cls, **kwargs):
        started.append(kwargs)
        return "run-x"

    monkeypatch.setattr(Build, "start", classmethod(fake_start))

    await publish(
        "ticket.transitioned",
        **_ticket(item, source=settings.tracker, status=settings.trigger_status),
    )

    assert not started


async def test_dispatch_refuses_a_merged_ticket_before_the_identity_check(
    druks_db, monkeypatch
) -> None:
    """A merged item refuses a new build before the identity check runs."""
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-10")
    await item.update(pr_number=7, branch="agent/old")
    await item.resolve(Resolution.MERGED, at=datetime.now(UTC))

    async def fake_start(cls, **kwargs):
        raise AssertionError("a merged item never starts")

    monkeypatch.setattr(Build, "start", classmethod(fake_start))

    with pytest.raises(TicketAlreadyMerged):
        await _dispatch(item)


async def test_dispatch_syncs_a_parked_build_instead_of_restarting(druks_db, monkeypatch) -> None:
    await _connect_github()
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-12")
    run = await seed_build_run(
        druks_db, work_item_id=item.id, state="parked", input_gate=ReviewWork.name
    )
    started = []

    async def fake_start(cls, **kwargs):
        started.append(kwargs)
        return "should-not-run"

    monkeypatch.setattr(Build, "start", classmethod(fake_start))

    assert await _dispatch(item) == run.id
    assert not started


async def test_dispatch_refuses_another_repo_than_the_ticket_has(druks_db) -> None:
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-13")
    other_repo = await ProjectRepo.create(project_id=item.project_id, full_name="o/other")

    with pytest.raises(TicketRepoMismatch, match="ACME-13 already has a build in o/r"):
        await Build.dispatch(ticket=_ticket(item), project_repo=other_repo)


async def test_update_clears_nullable_with_none_and_skips_omitted(druks_db) -> None:
    """update(pr_number=None) clears the column. An omitted branch keeps its value."""
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-4")
    await item.update(pr_number=9, branch="agent/keep")

    await item.update(pr_number=None)

    assert not item.pr_number
    assert item.branch == "agent/keep"


@pytest.mark.parametrize(
    ("source", "ticket_key", "held", "branch"),
    [
        ("linear", "ACME-5", {"agent/ACME-5", "agent/ACME-5-2"}, "agent/ACME-5-3"),
        ("github", "o/r#42", set(), "agent/issue-42"),
    ],
)
async def test_create_branch_takes_a_name_github_does_not_hold(
    druks_db, monkeypatch, source, ticket_key, held, branch
) -> None:
    item = await make_test_work_item(repo="o/r", title="t", source=source, ticket_key=ticket_key)
    created = []

    async def has_branch(repo, name):
        return name in held

    async def create_branch(repo, name):
        created.append((repo, name))

    async def get_client(repo):
        return SimpleNamespace(has_branch=has_branch, create_branch=create_branch)

    monkeypatch.setattr("druks.contrib.software_factory.models.Github.get_client", get_client)

    await item.create_branch()

    assert item.branch == branch
    assert created == [("o/r", branch)]


class _FakeTracker(Tracker):
    """Tickets that block one another, with no HTTP. ``blocking`` holds the tickets the
    Done ticket blocks, and each of them is blocked by ``blocked_by``."""

    def __init__(self, *, blocked_by: dict[str, bool], blocking: dict[str, dict] | None = None):
        super().__init__(status_names={})
        self.blocked_by = blocked_by
        self.blocking = blocking or {}

    async def get_ticket(self, key):
        # The Done subscriber takes the blocked tickets from get_blocking, whole.
        raise AssertionError(f"read {key} again")

    async def get_blocked_by(self, key):
        return self.blocked_by

    async def get_blocking(self, key):
        return list(self.blocking.values())

    async def get_status_name(self, key):
        return self.blocking[key]["status"]

    async def set_status(self, key, status):
        return

    async def aclose(self):
        return


@pytest.fixture
def started(monkeypatch) -> list[str]:
    keys = []

    async def start(cls, *, subject, **kwargs):
        keys.append(subject.ticket_key)
        return "run-x"

    monkeypatch.setattr(Build, "start", classmethod(start))
    return keys


def _use_tracker(monkeypatch, tracker: Tracker) -> None:
    async def get_tracker(cls, source=None):
        return tracker

    monkeypatch.setattr(SoftwareFactory, "get_tracker", classmethod(get_tracker))


async def test_dispatch_waits_on_an_open_blocker(druks_db, monkeypatch, started) -> None:
    await _connect_github()
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-20")
    tracker = _FakeTracker(blocked_by={"ACME-18": True, "ACME-19": False})
    _use_tracker(monkeypatch, tracker)

    with pytest.raises(TicketBlocked, match="ACME-20 is blocked by ACME-18, so"):
        await _dispatch(item)

    assert started == []
    [event] = await druks_db.scalars(select(Event))
    assert event.type == "build.waiting"
    assert event.payload["blockers"] == ["ACME-18"]
    assert item.refusal == "ACME-20 is blocked by ACME-18, so no build starts until they are done."


async def test_a_done_ticket_starts_each_ticket_it_blocks_at_the_trigger_status(
    druks_db, monkeypatch, started
) -> None:
    await _connect_github()
    settings = await SoftwareFactory.settings()
    ready_item = await make_test_work_item(
        repo="o/r", title="t", ticket_key="ACME-23", source=settings.tracker
    )
    resting_item = await make_test_work_item(
        repo="o/r", title="t", ticket_key="ACME-24", source=settings.tracker
    )
    blocked_tickets = {
        "ACME-23": _ticket(ready_item, status=settings.trigger_status),
        "ACME-24": _ticket(resting_item, status=settings.resting_status),
    }
    tracker = _FakeTracker(blocked_by={"ACME-22": False}, blocking=blocked_tickets)
    _use_tracker(monkeypatch, tracker)

    await publish(
        "ticket.transitioned",
        **_ticket(ready_item, identifier="ACME-22", status=settings.done_status),
    )

    assert started == ["ACME-23"]


async def test_a_done_ticket_leaves_a_ticket_with_another_open_blocker(
    druks_db, monkeypatch, started
) -> None:
    await _connect_github()
    settings = await SoftwareFactory.settings()
    item = await make_test_work_item(
        repo="o/r", title="t", ticket_key="ACME-26", source=settings.tracker
    )
    tracker = _FakeTracker(
        blocked_by={"ACME-25": False, "ACME-27": True},
        blocking={"ACME-26": _ticket(item, status=settings.trigger_status)},
    )
    _use_tracker(monkeypatch, tracker)

    await publish(
        "ticket.transitioned",
        **_ticket(item, identifier="ACME-25", status=settings.done_status),
    )

    assert started == []


async def test_a_blocker_at_another_status_starts_nothing(druks_db, monkeypatch, started) -> None:
    await _connect_github()
    settings = await SoftwareFactory.settings()
    item = await make_test_work_item(
        repo="o/r", title="t", ticket_key="ACME-29", source=settings.tracker
    )
    tracker = _FakeTracker(
        blocked_by={},
        blocking={"ACME-29": _ticket(item, status=settings.trigger_status)},
    )
    _use_tracker(monkeypatch, tracker)

    await publish(
        "ticket.transitioned",
        **_ticket(item, identifier="ACME-28", status=settings.in_review_status),
    )

    assert started == []


async def test_a_board_ticket_waits_for_its_blocker_and_starts_when_it_is_done(
    druks_db, started
) -> None:
    await _connect_github()
    await SoftwareFactory.override_setting("tracker", "druks")
    # A value kept from another tracker. The board's done status is fixed.
    await SoftwareFactory.override_setting("done_status", "Completed")
    project = await Project.create(name="Acme")
    project_repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    blocker = await Ticket.create(project_repo=project_repo, title="Define the contract")
    ticket = await Ticket.create(project_repo=project_repo, title="Use the contract")
    ticket.blocked_by = [blocker]

    await ticket.transition(Status.READY_FOR_AGENT)

    assert started == []

    await blocker.transition(Status.DONE)

    assert started == [ticket.identifier]


async def test_a_waiting_board_ticket_starts_when_an_edit_removes_its_open_blocker(
    druks_db, started
) -> None:
    await _connect_github()
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    project_repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    blocker = await Ticket.create(project_repo=project_repo, title="Define the contract")
    ticket = await Ticket.create(project_repo=project_repo, title="Use the contract")
    ticket.blocked_by = [blocker]
    await ticket.transition(Status.READY_FOR_AGENT)

    await ticket.replace_blockers([])

    assert started == [ticket.identifier]


async def test_a_waiting_board_ticket_that_leaves_ready_for_agent_cancels_its_work_item(
    druks_db, started
) -> None:
    await _connect_github()
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    project_repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    blocker = await Ticket.create(project_repo=project_repo, title="Define the contract")
    ticket = await Ticket.create(project_repo=project_repo, title="Use the contract")
    ticket.blocked_by = [blocker]
    await ticket.transition(Status.READY_FOR_AGENT)

    await ticket.transition(Status.BACKLOG)

    item = await WorkItem.get_for_ticket_key(source="druks", ticket_key=ticket.identifier)
    assert item.resolution == Resolution.CANCELLED


@pytest.mark.parametrize(("pr_number", "resolution"), [(None, Resolution.CANCELLED), (7, None)])
async def test_a_refused_ticket_that_leaves_the_trigger_after_a_build_cancels_an_item_with_no_pr(
    druks_db, pr_number, resolution
) -> None:
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    project_repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    ticket = await Ticket.create(project_repo=project_repo, title="Use the contract")
    item = await make_test_work_item(
        repo="acme/api", title="t", ticket_key=ticket.identifier, source="druks"
    )
    await seed_build_run(druks_db, work_item_id=item.id, state="failed")
    await item.update(pr_number=pr_number)
    # GitHub is not connected, so Druks refuses the build.
    await ticket.transition(Status.READY_FOR_AGENT)
    assert item.refusal

    await ticket.transition(Status.BACKLOG)

    assert item.resolution == resolution


async def test_a_started_build_keeps_its_work_item_when_the_ticket_moves(druks_db) -> None:
    await SoftwareFactory.override_setting("tracker", "druks")
    project = await Project.create(name="Acme")
    project_repo = await ProjectRepo.create(project_id=project.id, full_name="acme/api")
    ticket = await Ticket.create(project_repo=project_repo, title="Use the contract")
    item = await make_test_work_item(
        repo="acme/api", title="t", ticket_key=ticket.identifier, source="druks"
    )
    await seed_build_run(druks_db, work_item_id=item.id)

    await ticket.transition(Status.IN_PROGRESS)

    assert not item.resolution


async def test_dispatch_passes_the_done_blockers_to_the_build(druks_db, monkeypatch) -> None:
    await _connect_github()
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-32")
    _use_tracker(monkeypatch, _FakeTracker(blocked_by={"ACME-30": False, "ACME-31": False}))
    started = []

    async def fake_start(cls, **kwargs):
        started.append(kwargs)
        return "run-x"

    monkeypatch.setattr(Build, "start", classmethod(fake_start))

    await _dispatch(item)

    assert started[0]["blockers"] == ["ACME-30", "ACME-31"]


async def test_each_blocker_gives_its_merged_pr_or_its_key(druks_db) -> None:
    blocker_item = await make_test_work_item(
        repo="o/api", title="Add the endpoint", ticket_key="ACME-33"
    )
    await blocker_item.update(pr_number=12)
    await blocker_item.resolve(Resolution.MERGED, at=datetime.now(UTC))
    build = Build()
    build.input = Build._run_input_model(blockers=("ACME-33", "ACME-34"))
    build.subject = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-35")

    blockers = await Build._load_blockers.__wrapped__(build)

    assert blockers == [
        {"repo": "o/api", "pr_number": 12, "title": "Add the endpoint"},
        {"ticket_key": "ACME-34", "pr_number": None},
    ]


def _use_blockers_pull_request(monkeypatch, *, draft: bool = False) -> None:
    """GitHub's answer about the pull request of a blocker."""
    github = SimpleNamespace(
        get_pull_request=AsyncMock(return_value={"state": "open", "draft": draft})
    )
    monkeypatch.setattr(
        "druks.contrib.software_factory.workflows.Github.get_client",
        AsyncMock(return_value=github),
    )


async def test_dispatch_starts_a_ticket_on_its_one_open_blocker_whose_pr_is_out_of_draft(
    druks_db, monkeypatch
) -> None:
    await _connect_github()
    blocker = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-40")
    await blocker.update(pr_number=41)
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-42")
    _use_tracker(monkeypatch, _FakeTracker(blocked_by={"ACME-40": True}))
    _use_blockers_pull_request(monkeypatch)
    started = []

    async def fake_start(cls, **kwargs):
        started.append(kwargs)
        return "run-x"

    monkeypatch.setattr(Build, "start", classmethod(fake_start))

    await _dispatch(item)

    assert started[0]["base_ticket"] == "ACME-40"


async def test_dispatch_waits_on_a_blocker_whose_pr_is_still_a_draft(
    druks_db, monkeypatch, started
) -> None:
    await _connect_github()
    blocker = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-36")
    await blocker.update(pr_number=37)
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-38")
    _use_tracker(monkeypatch, _FakeTracker(blocked_by={"ACME-36": True}))
    _use_blockers_pull_request(monkeypatch, draft=True)

    with pytest.raises(TicketBlocked):
        await _dispatch(item)

    assert started == []


async def test_dispatch_waits_on_an_open_pr_in_another_repo(druks_db, monkeypatch, started) -> None:
    await _connect_github()
    other_repo_blocker = await make_test_work_item(repo="o/api", title="t", ticket_key="ACME-73")
    await other_repo_blocker.update(pr_number=74)
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-75")
    _use_tracker(monkeypatch, _FakeTracker(blocked_by={"ACME-73": True}))

    with pytest.raises(TicketBlocked, match="ACME-73"):
        await _dispatch(item)

    assert started == []


async def test_dispatch_waits_for_the_merges_when_two_blockers_have_work_in_its_repo(
    druks_db, monkeypatch, started
) -> None:
    """A branch holds the change of one blocker, and a blocker that merged is not on
    another's branch."""
    await _connect_github()
    merged_blocker = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-76")
    await merged_blocker.update(pr_number=77)
    await merged_blocker.resolve(Resolution.MERGED, at=datetime.now(UTC))
    open_blocker = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-78")
    await open_blocker.update(pr_number=79)
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-84")
    _use_tracker(monkeypatch, _FakeTracker(blocked_by={"ACME-78": True, "ACME-76": False}))
    _use_blockers_pull_request(monkeypatch)

    with pytest.raises(TicketBlocked, match="ACME-78"):
        await _dispatch(item)

    assert started == []


async def test_a_blockers_pr_starts_the_tickets_it_blocks_when_it_leaves_draft_not_when_it_opens(
    druks_db, monkeypatch, started
) -> None:
    await _connect_github()
    settings = await SoftwareFactory.settings()
    blocker = await make_test_work_item(
        repo="o/r", title="t", ticket_key="ACME-51", source=settings.tracker
    )
    await blocker.update(branch="agent/ACME-51")
    dependent = await make_test_work_item(
        repo="o/r", title="t", ticket_key="ACME-52", source=settings.tracker
    )
    _use_tracker(
        monkeypatch,
        _FakeTracker(
            blocked_by={"ACME-51": True},
            blocking={"ACME-52": _ticket(dependent, status=settings.trigger_status)},
        ),
    )
    _use_blockers_pull_request(monkeypatch)

    await publish(
        "github.pr_opened",
        repo="o/r",
        pr_number=53,
        branch="agent/ACME-51",
        base_branch="main",
        is_fork=False,
    )

    assert started == []

    await publish("github.pr_ready_for_review", repo="o/r", pr_number=53, is_fork=False)

    assert started == ["ACME-52"]


async def test_the_blocker_that_the_build_starts_on_carries_its_branch(druks_db) -> None:
    same_repo = await make_test_work_item(repo="o/r", title="Same", ticket_key="ACME-60")
    await same_repo.update(branch="agent/ACME-60", pr_number=61)
    other_repo = await make_test_work_item(repo="o/api", title="Other", ticket_key="ACME-62")
    await other_repo.update(branch="agent/ACME-62", pr_number=63)
    build = Build()
    build.input = Build._run_input_model(blockers=("ACME-60", "ACME-62"), base_ticket="ACME-60")
    build.subject = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-64")

    blockers = await Build._load_blockers.__wrapped__(build)

    assert blockers == [
        {"repo": "o/r", "pr_number": 61, "title": "Same", "branch": "agent/ACME-60"},
        {"repo": "o/api", "pr_number": 63, "title": "Other"},
    ]


async def test_a_branch_on_a_blockers_pr_keeps_that_pr_and_the_commit_it_starts_on(
    druks_db, monkeypatch
) -> None:
    item = await make_test_work_item(repo="o/r", title="t", source="linear", ticket_key="ACME-65")
    github = SimpleNamespace(
        has_branch=AsyncMock(return_value=False), create_branch=AsyncMock(return_value="a1b2c3")
    )
    monkeypatch.setattr(
        "druks.contrib.software_factory.models.Github.get_client", AsyncMock(return_value=github)
    )

    await item.create_branch(base={"branch": "agent/ACME-60", "pr_number": 61})

    github.create_branch.assert_awaited_once_with("o/r", "agent/ACME-65", base="agent/ACME-60")
    assert (item.base_pr_number, item.base_sha) == (61, "a1b2c3")


async def _a_branch_that_follows_a_blockers_pr(monkeypatch, *, blocker: dict, pr_base: str):
    """A work item whose branch follows PR 81 and sits on ``old-tip``. GitHub gives PR 81 as
    ``blocker``. The item's own PR 83 targets ``pr_base``. A move puts its branch on
    ``new-tip``."""
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-82")
    await item.update(branch="agent/ACME-82", pr_number=83, base_pr_number=81, base_sha="old-tip")
    pull_requests = {81: blocker, 83: {"base": {"ref": pr_base}}}
    github = SimpleNamespace(
        get_pull_request=AsyncMock(side_effect=lambda repo, number: pull_requests[number]),
        get_merge_commit=AsyncMock(return_value="merge-sha"),
        get_repository=AsyncMock(return_value={"default_branch": "main"}),
        update_pull_request_base=AsyncMock(),
        has_commit=AsyncMock(return_value=False),
        rebase_branch=AsyncMock(return_value="new-tip"),
    )
    monkeypatch.setattr(
        "druks.contrib.software_factory.tasks.Github.get_client", AsyncMock(return_value=github)
    )
    monkeypatch.setattr(Build, "answer", AsyncMock())
    monkeypatch.setattr(follow_blocker, "enqueue", AsyncMock())
    return item, github


_OPEN_BLOCKER = {"state": "open", "merged": False, "head": {"ref": "agent/ACME-80"}}
_MERGED_BLOCKER = {"state": "closed", "merged": True, "head": {"ref": "agent/ACME-80"}}


async def test_a_branch_moves_onto_the_new_tip_of_its_open_blocker_from_the_commit_it_sits_on(
    druks_db, monkeypatch
) -> None:
    item, github = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_OPEN_BLOCKER, pr_base="agent/ACME-80"
    )

    await follow_blocker._function(work_item_id=item.id)

    github.rebase_branch.assert_awaited_once_with(
        "o/r", "agent/ACME-82", onto="agent/ACME-80", since="old-tip"
    )
    assert (item.base_pr_number, item.base_sha) == (81, "new-tip")
    [event] = await druks_db.scalars(select(Event).where(Event.type == "build.base_updated"))
    assert event.payload == {"branch": "agent/ACME-80"}
    # A build that waits for its blocker's merge reads where its branch sits again.
    Build.answer.assert_awaited_once_with(item, "pr.changed", action="moved")


@pytest.mark.parametrize(
    ("pr_base", "new_bases"),
    [
        ("agent/ACME-80", ["main"]),
        # GitHub moves the PR itself when the merge deletes the blocker's branch.
        ("main", []),
    ],
)
async def test_a_branch_moves_onto_the_default_branch_after_its_blocker_merged(
    druks_db, monkeypatch, pr_base, new_bases
) -> None:
    item, github = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_MERGED_BLOCKER, pr_base=pr_base
    )

    await follow_blocker._function(work_item_id=item.id)

    assert [call.kwargs["base"] for call in github.update_pull_request_base.await_args_list] == (
        new_bases
    )
    github.rebase_branch.assert_awaited_once_with(
        "o/r", "agent/ACME-82", onto="main", since="old-tip"
    )
    assert (item.base_pr_number, item.base_sha) == (None, None)


async def test_a_branch_that_its_implementer_moved_onto_the_merge_stays_and_its_build_goes_on(
    druks_db, monkeypatch
) -> None:
    item, github = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_MERGED_BLOCKER, pr_base="main"
    )
    github.has_commit.return_value = True
    github.rebase_branch.side_effect = GitHubRebaseError("agent/ACME-82 does not sit on old-tip")
    run = await seed_build_run(druks_db, work_item_id=item.id, state="running")

    await follow_blocker._function(work_item_id=item.id)

    github.get_merge_commit.assert_awaited_once_with("o/r", 81)
    github.has_commit.assert_awaited_once_with("o/r", "agent/ACME-82", "merge-sha")
    await druks_db.refresh(run)
    assert not run.failure
    assert (item.base_pr_number, item.base_sha) == (None, None)
    Build.answer.assert_awaited_once_with(item, "pr.changed", action="moved")


async def test_a_change_that_cannot_apply_stops_the_build_with_the_reason(
    druks_db, monkeypatch
) -> None:
    item, github = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_OPEN_BLOCKER, pr_base="agent/ACME-80"
    )
    github.rebase_branch.side_effect = GitHubRebaseError(
        "agent/ACME-82 conflicts with agent/ACME-80"
    )
    run = await seed_build_run(druks_db, work_item_id=item.id, state="running")

    await follow_blocker._function(work_item_id=item.id)

    await druks_db.refresh(run)
    assert run.failure == "agent/ACME-82 conflicts with agent/ACME-80"
    assert item.base_sha == "old-tip"


async def test_a_branch_with_no_pr_yet_stays_where_it_is(druks_db, monkeypatch) -> None:
    """Its implementer still works on it. It moves when its PR opens."""
    item, github = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_OPEN_BLOCKER, pr_base="agent/ACME-80"
    )
    await item.update(pr_number=None)

    await follow_blocker._function(work_item_id=item.id)

    github.rebase_branch.assert_not_awaited()


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        ("github.pr_synchronized", {"branch": "agent/ACME-80"}),
        (
            "github.pr_closed",
            {"branch": "agent/ACME-80", "merged": True, "resolved_at": datetime.now(UTC)},
        ),
    ],
)
async def test_a_push_to_a_blocker_or_its_merge_moves_each_branch_that_follows_its_pr(
    druks_db, monkeypatch, topic, payload
) -> None:
    item, _ = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_OPEN_BLOCKER, pr_base="agent/ACME-80"
    )

    await publish(topic, repo="o/r", pr_number=81, **payload)

    follow_blocker.enqueue.assert_awaited_once_with(work_item_id=item.id)


@pytest.mark.parametrize(
    ("pr_number", "failure"),
    [
        (81, "agent/ACME-80 (#81) closed without a merge"),
        # A fork can give its branch the name of the blocker's branch.
        (90, None),
    ],
)
async def test_only_the_blockers_pr_that_closes_without_a_merge_stops_the_builds_that_follow_it(
    druks_db, monkeypatch, pr_number, failure
) -> None:
    item, _ = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_OPEN_BLOCKER, pr_base="agent/ACME-80"
    )
    run = await seed_build_run(druks_db, work_item_id=item.id, state="running")

    await publish(
        "github.pr_closed",
        repo="o/r",
        pr_number=pr_number,
        branch="agent/ACME-80",
        merged=False,
        resolved_at=datetime.now(UTC),
    )

    await druks_db.refresh(run)
    assert run.failure == failure


async def test_a_branch_that_follows_a_blockers_pr_moves_when_its_own_pr_opens(
    druks_db, monkeypatch
) -> None:
    """The blocker can change or merge while the build has no PR."""
    item, _ = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_OPEN_BLOCKER, pr_base="agent/ACME-80"
    )
    await item.update(pr_number=None)

    await publish(
        "github.pr_opened",
        repo="o/r",
        pr_number=83,
        branch="agent/ACME-82",
        base_branch="agent/ACME-80",
        is_fork=False,
    )

    assert item.pr_number == 83
    follow_blocker.enqueue.assert_awaited_once_with(work_item_id=item.id)


async def test_a_review_wakes_the_build_that_waits_for_its_blocker(druks_db, monkeypatch) -> None:
    item, _ = await _a_branch_that_follows_a_blockers_pr(
        monkeypatch, blocker=_OPEN_BLOCKER, pr_base="agent/ACME-80"
    )

    await publish(
        "github.pr_review_submitted",
        repo="o/r",
        pr_number=83,
        branch="agent/ACME-82",
        action="request_changes",
        reviewer="paulo",
        author_is_bot=False,
        author_can_write=True,
        body="Rename it.",
        is_latest_commit=True,
    )

    Build.answer.assert_awaited_once_with(
        item, "pr.changed", action="request_changes", reviewer="paulo", body="Rename it."
    )


@pytest.mark.parametrize("login", ["ana-gh", None])
async def test_dispatch_names_the_assignees_login_from_their_own_github_sign_in(
    druks_db, monkeypatch, login
) -> None:
    await _connect_github()
    assignee = await Account.get_or_create(druks_db, "ana@example.com")
    if login:
        await VaultSecret.connect(
            druks_db,
            Audience.service("github"),
            account_id=assignee.id,
            refresh_token="ghr",
            scopes=[],
            identity={"authority": GITHUB_AUTHORITY, "subject": "100", "login": login},
        )
    item = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-90")
    tracker = _FakeTracker(blocked_by={})
    tracker.get_account_id = AsyncMock(return_value=assignee.id)
    _use_tracker(monkeypatch, tracker)
    started = []

    async def fake_start(cls, **kwargs):
        started.append(kwargs)
        return "run-x"

    monkeypatch.setattr(Build, "start", classmethod(fake_start))

    await _dispatch(item)

    assert started[0]["assignee_github_login"] == login


async def test_the_assignee_review_asks_the_login_that_druks_resolved(druks_db, monkeypatch):
    github = SimpleNamespace(request_pull_request_reviewers=AsyncMock())
    monkeypatch.setattr(
        "druks.contrib.software_factory.workflows.Github.get_client",
        AsyncMock(return_value=github),
    )
    monkeypatch.setattr(Build, "pr_number", 7)
    build = Build()
    build.input = Build._run_input_model(assignee_github_login="ana-gh")
    build.subject = await make_test_work_item(repo="o/r", title="t", ticket_key="ACME-91")

    await build.request_assignee_review()

    github.request_pull_request_reviewers.assert_awaited_once_with("o/r", 7, ["ana-gh"])
