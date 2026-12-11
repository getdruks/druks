from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import connect_service
from druks.contrib.software_factory.app import SoftwareFactory
from druks.contrib.software_factory.models import WorkItem
from druks.contrib.software_factory.ticketing.base import Tracker
from druks.contrib.software_factory.workflows import Build, PullRequestReview
from druks.db import db_session
from druks.services.github.client import GitHubAppClient
from druks.services.github.exceptions import GitHubAppNotInstalledError
from fastapi.testclient import TestClient
from githubkit.exception import RequestError, RequestFailed
from githubkit.response import Response


@pytest.fixture
async def client(tmp_path: Path, druks_db):
    from druks.testing import asgi_client, configure_app_for_test, make_settings

    app = configure_app_for_test(settings=make_settings(tmp_path))
    async with asgi_client(app) as client:
        yield client


def _stub_profile_dispatch(monkeypatch):
    """Profile.dispatch hits DBOS's queue — route tests only prove they hand it
    the registered repo."""
    from druks.contrib.software_factory.workflows import Profile

    calls: list[dict] = []

    async def _dispatch(cls, repo, *, refresh_only=False):
        calls.append({"repo_id": repo.id, "refresh_only": refresh_only})
        return "fake-run-id"

    monkeypatch.setattr(Profile, "dispatch", classmethod(_dispatch))
    return calls


async def test_get_project_returns_the_summary_or_404(client: TestClient):
    created = (await client.post("/api/software_factory/projects", json={"name": "Acme"})).json()

    fetched = await client.get(f"/api/software_factory/projects/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == created
    assert (await client.get("/api/software_factory/projects/999999")).status_code == 404


async def test_adding_a_repo_dispatches_a_profile_run(client: TestClient, monkeypatch):
    calls = _stub_profile_dispatch(monkeypatch)

    project = (await client.post("/api/software_factory/projects", json={"name": "Acme"})).json()
    repo = (
        await client.post(
            f"/api/software_factory/projects/{project['id']}/repos",
            json={"fullName": "acme/widget"},
        )
    ).json()

    assert calls == [
        {
            "repo_id": int(repo["id"]),
            "refresh_only": False,
        }
    ]
    assert repo["profile"] == {}


async def test_adding_a_repo_survives_when_github_is_not_connected(client: TestClient):
    # Registering a repo is metadata; a missing GitHub identity defers profiling
    # but must not discard the repo — a rollback would 500 and lose it.
    project = (await client.post("/api/software_factory/projects", json={"name": "Acme"})).json()
    response = await client.post(
        f"/api/software_factory/projects/{project['id']}/repos",
        json={"fullName": "acme/widget"},
    )

    assert response.status_code == 201
    assert response.json()["fullName"] == "acme/widget"


@pytest.mark.parametrize("full_name", ["acme/widget", "Acme/Widget"])
async def test_adding_a_repo_another_project_holds_answers_a_409(
    client: TestClient, monkeypatch, full_name: str
):
    """A repo belongs to one project in any letter case. The 409 names that project
    and leaves the repo rows, the work items, and profiling alone."""
    from druks.contrib.software_factory.models import Project, ProjectRepo, WorkItem

    profile_calls = _stub_profile_dispatch(monkeypatch)
    owner = await Project.create(name="Owner")
    other = await Project.create(name="Other")
    repo = await ProjectRepo.create(project_id=owner.id, full_name="acme/widget")
    work_item = await _make_work_item(owner.id, "ENG-1")
    owner_id, repo_id, work_item_id = owner.id, repo.id, work_item.id

    response = await client.post(
        f"/api/software_factory/projects/{other.id}/repos", json={"fullName": full_name}
    )

    assert response.status_code == 409
    assert "Owner" in response.json()["detail"]
    # The route ran on its own session. Drop the cached instances so the reads
    # below come from the database.
    db_session().expunge_all()
    assert [(row.id, row.project_id, row.full_name) for row in await ProjectRepo.all()] == [
        (repo_id, owner_id, "acme/widget")
    ]
    assert (await WorkItem.get_or_none(id=work_item_id)).project_id == owner_id
    assert profile_calls == []


async def test_profile_endpoint_dispatches(client: TestClient, monkeypatch):
    # Concurrency is the Profile workflow's subject-unique lock, not the route's
    # job — the route always dispatches and start() dedups against a live run.
    from druks.contrib.software_factory.models import Project, ProjectRepo

    calls = _stub_profile_dispatch(monkeypatch)
    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/widget")

    response = await client.post(
        f"/api/software_factory/projects/{project.id}/repos/{repo.id}/profile"
    )

    assert response.status_code == 200
    assert calls == [
        {
            "repo_id": repo.id,
            "refresh_only": False,
        }
    ]


async def test_nested_repo_routes_are_scoped_to_their_project(client: TestClient, monkeypatch):
    """PATCH / profile / DELETE reached through the wrong project's URL are 404 and
    side-effect-free — the routes scope by (project_id, repo_id), not repo_id alone."""
    from druks.contrib.software_factory.models import Project, ProjectRepo

    profile_calls = _stub_profile_dispatch(monkeypatch)
    owner = await Project.create(name="Owner")
    other = await Project.create(name="Other")
    repo_id = (await ProjectRepo.create(project_id=owner.id, full_name="acme/widget")).id

    wrong = f"/api/software_factory/projects/{other.id}/repos/{repo_id}"
    assert (await client.patch(wrong, json={"purpose": "infra"})).status_code == 404
    assert (await client.post(f"{wrong}/profile")).status_code == 404
    assert (await client.delete(wrong)).status_code == 404
    # None of the wrong-parent calls mutated the repo or dispatched a profile run.
    assert (await ProjectRepo.get_or_none(id=repo_id)).purpose is None
    assert profile_calls == []

    # Through its own project the repo mutates and deletes as normal.
    right = f"/api/software_factory/projects/{owner.id}/repos/{repo_id}"
    patched = await client.patch(right, json={"purpose": "infra"})
    assert patched.status_code == 200
    assert patched.json()["purpose"] == "infra"
    assert (await client.delete(right)).status_code == 204
    assert await ProjectRepo.get_or_none(id=repo_id) is None


async def _make_work_item(project_id: int, ticket_key: str, *, resolved: bool = False):
    from datetime import datetime

    from druks.contrib.software_factory.models import WorkItem

    item = await WorkItem.create(
        project_id=project_id,
        title=ticket_key,
        ticket_key=ticket_key,
        repo="acme/widget",
    )
    if resolved:
        item.resolution = "closed"
        item.resolved_at = datetime(2026, 1, 1)
    return item


async def test_deleting_a_project_cascades_its_work_items_and_spares_others(
    client: TestClient, druks_db
):
    """DELETE cascades: the project and every work item it owns go, with no 409
    reference guard — while another project's graph is left fully intact."""
    from druks.contrib.software_factory.models import Project, WorkItem

    target = await Project.create(name="Target")
    control = await Project.create(name="Control")
    doomed = await _make_work_item(target.id, "ENG-1")
    doomed_resolved = await _make_work_item(target.id, "ENG-2", resolved=True)
    survivor = await _make_work_item(control.id, "ENG-3")
    target_id, control_id = target.id, control.id
    doomed_id, doomed_resolved_id, survivor_id = doomed.id, doomed_resolved.id, survivor.id

    response = await client.delete(f"/api/software_factory/projects/{target_id}")

    assert response.status_code == 204
    # The route committed on its own session; drop the ambient session's identity
    # map so the reads below reflect the committed graph, not cached instances.
    db_session().expunge_all()
    assert await Project.get(target_id) is None
    assert await WorkItem.get_or_none(id=doomed_id) is None
    assert await WorkItem.get_or_none(id=doomed_resolved_id) is None
    # The control project and its work item are untouched.
    assert await Project.get(control_id) is not None
    assert await WorkItem.get_or_none(id=survivor_id) is not None


async def test_the_repo_subject_read_side_mounts(client: TestClient, druks_db):
    """Profile is about a repo, so the repo gets the board and the page it never had —
    its own runs' status and timeline, keyed by the repo's id."""
    from druks.contrib.software_factory.models import Project, ProjectRepo
    from druks.contrib.software_factory.workflows import Profile
    from druks.testing import seed_run

    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/widget")
    await seed_run(druks_db, kind=Profile.kind, subject=repo, state="running")

    (row,) = (await client.get("/api/software_factory/project_repo")).json()["rows"]
    assert row["summary"]["id"] == str(repo.id)
    assert row["summary"]["fullName"] == "acme/widget"
    assert row["status"]["state"] == "running"

    detail = (await client.get(f"/api/software_factory/project_repo/{repo.id}")).json()
    assert detail["summary"]["fullName"] == "acme/widget"
    assert [entry["kind"] for entry in detail["timeline"]] == [Profile.kind]


async def _connect_github(monkeypatch, *, reaches: bool) -> None:
    async def get_installation(self, owner_or_repo: str) -> SimpleNamespace:
        if reaches:
            return SimpleNamespace(id=7)
        raise GitHubAppNotInstalledError(owner_or_repo, app="druks-operator")

    monkeypatch.setattr(GitHubAppClient, "get_installation", get_installation)
    await connect_service(
        "github",
        identity={"app_id": "1", "slug": "druks-operator"},
        secrets={"private_key": "operator-pem", "webhook_secret": "hook-secret"},
    )


async def test_a_first_review_registers_the_repo_and_dispatches_its_profile(
    client: TestClient, monkeypatch
):
    """No project exists. The review of a repo that the App reaches registers the repo
    as the Projects page does."""
    calls = _stub_profile_dispatch(monkeypatch)
    await _connect_github(monkeypatch, reaches=True)

    async def start(cls, **kwargs):
        return "review-run-id"

    monkeypatch.setattr(PullRequestReview, "start", classmethod(start))

    response = await client.post(
        "/api/software_factory/reviews", json={"repo": "acme/widget", "prNumber": 7}
    )

    assert response.status_code == 202
    (project,) = (await client.get("/api/software_factory/projects")).json()["projects"]
    assert project["name"] == "widget"
    (repo,) = project["repos"]
    assert repo["fullName"] == "acme/widget"
    assert calls == [{"repo_id": int(repo["id"]), "refresh_only": False}]


async def test_a_first_build_registers_the_repo_and_opens_there(client: TestClient, monkeypatch):
    """The project and the labels of the Linear ticket name no repo. The start names one
    that the App reaches."""
    _stub_profile_dispatch(monkeypatch)
    await _connect_github(monkeypatch, reaches=True)

    class _Tracker(Tracker):
        async def get_ticket(self, key):
            return {
                "source": "linear",
                "identifier": key,
                "title": "Build the agent route",
                "url": f"https://linear.app/acme/issue/{key}",
                "project_name": "Q3 launch",
                "labels": [],
                "assignee_id": None,
                "assignee_email": None,
                "assignee_name": None,
            }

        async def get_status_name(self, key):
            return "Backlog"

        async def set_status(self, key, status):
            pass

        async def aclose(self):
            pass

    async def get_tracker(cls, source=None):
        return _Tracker(status_names={})

    async def start(cls, **kwargs):
        return "build-run-id"

    monkeypatch.setattr(SoftwareFactory, "get_tracker", classmethod(get_tracker))
    monkeypatch.setattr(Build, "start", classmethod(start))

    response = await client.post(
        "/api/software_factory/work-items/ENG-831/start", json={"repo": "acme/widget"}
    )

    assert response.status_code == 202
    item = await WorkItem.get_for_ticket_key(source="linear", ticket_key="ENG-831")
    assert item.repo == "acme/widget"


async def test_a_repo_that_the_app_cannot_reach_is_refused(client: TestClient, monkeypatch):
    await _connect_github(monkeypatch, reaches=False)

    response = await client.post(
        "/api/software_factory/reviews", json={"repo": "acme/nowhere", "prNumber": 7}
    )

    assert response.status_code == 404
    assert response.json()["code"] == "REPO_UNREACHABLE"
    assert not (await client.get("/api/software_factory/projects")).json()["projects"]


MACHINES = {
    "standard": {"provider": "exe"},
    "big": {"provider": "exe", "cpu": 8, "memory_gb": 16},
    "big-twin": {"provider": "exe", "cpu": 8, "memory_gb": 16},
}


def _machines_client(tmp_path: Path, **sandbox: object):
    from druks.testing import asgi_client, configure_app_for_test, make_settings

    settings = make_settings(
        tmp_path, sandbox={"machines": MACHINES, "machine": "standard", **sandbox}
    )
    return asgi_client(configure_app_for_test(settings=settings))


async def _rigged_repo(**fields):
    from druks.contrib.software_factory.models import Project, ProjectRepo

    project = await Project.create(name="Acme")
    repo = await ProjectRepo.create(project_id=project.id, full_name="acme/widget", **fields)
    rig = {"setup": ".druks/software_factory/rig.sh", "cpu": 4, "memory_gb": 8}
    await repo.set_profile(baseline={}, effective={"rig": rig})
    return repo


@pytest.mark.parametrize(
    ("rig_machine", "pins", "resolved"),
    [
        ("", {}, "big"),
        ("standard", {}, "standard"),
        ("big-twin", {}, "big-twin"),
        ("standard", {"software_factory.rig": "big"}, "big"),
    ],
    ids=["first_that_fits", "chosen", "chosen_among_equals", "pinned"],
)
async def test_the_projects_list_shows_the_machine_of_each_rig(
    tmp_path: Path, druks_db, rig_machine, pins, resolved
):
    await _rigged_repo(rig_machine=rig_machine)

    async with _machines_client(tmp_path, pins=pins) as client:
        body = (await client.get("/api/software_factory/projects")).json()

    assert body["machines"] == [
        {"value": "standard", "label": "standard (exe, no size)"},
        {"value": "big", "label": "big (exe, 8 cpu, 16 GB)"},
        {"value": "big-twin", "label": "big-twin (exe, 8 cpu, 16 GB)"},
    ]
    assert body["rigPin"] == pins.get("software_factory.rig", "")
    (repo,) = body["projects"][0]["repos"]
    assert (repo["rigMachine"], repo["resolvedRigMachine"]) == (rig_machine, resolved)


async def test_a_rig_that_no_machine_fits_resolves_to_no_machine(tmp_path: Path, druks_db):
    repo = await _rigged_repo()
    await repo.set_profile(baseline={}, effective={"rig": {"setup": "rig.sh", "cpu": 32}})

    async with _machines_client(tmp_path) as client:
        body = (await client.get("/api/software_factory/projects")).json()

    assert body["projects"][0]["repos"][0]["resolvedRigMachine"] == ""


async def test_the_operator_chooses_the_machine_of_a_repo_s_rig(tmp_path: Path, druks_db):
    from druks.contrib.software_factory.models import ProjectRepo

    repo = await _rigged_repo()
    url = f"/api/software_factory/projects/{repo.project_id}/repos/{repo.id}"

    async with _machines_client(tmp_path) as client:
        chosen = await client.patch(url, json={"rigMachine": "standard"})
        unknown = await client.patch(url, json={"rigMachine": "huge"})

    assert chosen.status_code == 200
    assert (chosen.json()["rigMachine"], chosen.json()["resolvedRigMachine"]) == (
        "standard",
        "standard",
    )
    assert unknown.status_code == 400
    assert unknown.json()["detail"] == (
        "No machine is named 'huge'. The machines are: standard, big, big-twin. Name one of them."
    )
    db_session().expunge_all()
    assert (await ProjectRepo.get_or_none(id=repo.id)).rig_machine == "standard"


async def test_only_an_admin_chooses_the_machine_of_a_repo_s_rig(tmp_path: Path, druks_db):
    from druks.accounts import Account
    from druks.contrib.software_factory.models import ProjectRepo

    await Account.get_or_create(db_session(), "admin@example.com")
    repo = await _rigged_repo()
    url = f"/api/software_factory/projects/{repo.project_id}/repos/{repo.id}"

    async with _machines_client(tmp_path) as client:
        refused = await client.patch(url, json={"rigMachine": "standard"})
        purpose = await client.patch(url, json={"purpose": "The widget"})

    assert refused.status_code == 403
    assert purpose.status_code == 200
    db_session().expunge_all()
    row = await ProjectRepo.get_or_none(id=repo.id)
    assert (row.rig_machine, row.purpose) == ("", "The widget")


async def test_a_key_of_an_admin_does_not_choose_the_machine_of_a_repo_s_rig(
    tmp_path: Path, druks_db
):
    from druks.accounts import Account
    from druks.accounts.models import PersonalAccessToken
    from druks.contrib.software_factory.models import ProjectRepo
    from druks.testing import asgi_client, configure_app_for_test, make_settings

    admin = await Account.get_or_create(db_session(), "admin@example.com")
    assert admin.is_admin
    _, key = await PersonalAccessToken.create(db_session(), account_id=admin.id, name="script")
    headers = {"Authorization": f"Bearer {key}"}
    repo = await _rigged_repo()
    url = f"/api/software_factory/projects/{repo.project_id}/repos/{repo.id}"
    settings = make_settings(tmp_path, sandbox={"machines": MACHINES, "machine": "standard"})
    # The identity checks of the API run here, so that the key is the caller.
    app = configure_app_for_test(settings=settings, authenticated=False)

    async with asgi_client(app) as client:
        refused = await client.patch(url, json={"rigMachine": "standard"}, headers=headers)
        purpose = await client.patch(url, json={"purpose": "The widget"}, headers=headers)

    assert refused.status_code == 403
    assert purpose.status_code == 200
    db_session().expunge_all()
    row = await ProjectRepo.get_or_none(id=repo.id)
    assert (row.rig_machine, row.purpose) == ("", "The widget")


async def test_a_pinned_rig_refuses_the_operator_s_choice(tmp_path: Path, druks_db):
    repo = await _rigged_repo()
    url = f"/api/software_factory/projects/{repo.project_id}/repos/{repo.id}"

    async with _machines_client(tmp_path, pins={"software_factory.rig": "big"}) as client:
        refused = await client.patch(url, json={"rigMachine": "standard"})

    assert refused.status_code == 409
    assert "'big'" in refused.json()["detail"]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            RequestError(httpx.ConnectError("Temporary failure in name resolution")),
            "GitHub did not answer. Try again later.",
        ),
        (
            RequestFailed(
                Response(
                    httpx.Response(401, request=httpx.Request("GET", "https://api.github.com")),
                    Any,
                )
            ),
            "GitHub answered with the status 401.",
        ),
    ],
)
async def test_a_ticket_for_a_new_repo_is_a_502_when_github_fails(
    client: TestClient, monkeypatch, error, message
):
    # The board exists only for the druks tracker.
    await SoftwareFactory.override_setting("tracker", "druks")
    await _connect_github(monkeypatch, reaches=True)

    async def get_installation(self, owner_or_repo: str):
        raise error

    monkeypatch.setattr(GitHubAppClient, "get_installation", get_installation)

    response = await client.post(
        "/api/software_factory/tickets", json={"title": "Fix it", "repo": "acme/widget"}
    )

    assert response.status_code == 502
    assert response.json()["message"] == message
    assert not (await client.get("/api/software_factory/projects")).json()["projects"]
