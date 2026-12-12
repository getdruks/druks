from types import SimpleNamespace

import pytest
from conftest import connect_service
from druks.apps.exceptions import AppConfigError
from druks.contrib.software_factory import models, workflows
from druks.contrib.software_factory.app import SoftwareFactory, check_rig_machines
from druks.contrib.software_factory.models import Project, ProjectRepo
from druks.contrib.software_factory.policy import RepoPolicy, Rig, Size, VerificationProfile
from druks.contrib.software_factory.workflows import BuildWorkspace, Profile
from druks.db import db_session
from druks.durable.engine import configure_engine
from druks.sandbox import Sandbox, datastructures
from druks.services.exceptions import ServiceNotConnectedError
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import SkillCollection
from druks.testing import make_settings
from sqlalchemy import update


@pytest.fixture(autouse=True)
async def _passthrough_step(monkeypatch, druks_db):
    # run() is itself a durable step of a single-operation workflow. The fixture routes
    # it straight through. The test then needs no live DBOS runtime.
    configure_engine(await druks_db.connection())

    async def _run_step(_options, function):
        return await function()

    monkeypatch.setattr("druks.workflows.DBOS.run_step_async", _run_step)
    yield
    configure_engine(None)


async def _seed_repo() -> ProjectRepo:
    project = await Project.create(name="Acme")
    return await ProjectRepo.create(project_id=project.id, full_name="acme/widget")


async def _seed_skills(*names: str, disabled: tuple[str, ...] = ()) -> None:
    collection = await SkillCollection.create(
        db_session(),
        source="test",
        name="test skills",
        skills=[
            InstalledSkill(name=name, description=f"{name} skill", path=name, content_hash="x")
            for name in names
        ],
    )
    for skill in collection.skills:
        if skill.name in disabled:
            skill.enabled = False


def _profiled(**overrides) -> dict:
    baseline = {
        "languages": ["python"],
        "frameworks": ["django"],
        "package_managers": ["uv"],
        "stack_summary": "A Django backend.",
        "verification": {
            "test_commands": [{"command": "pytest", "ci_check": "Backend / tests"}],
            "lint_commands": [{"command": "ruff check .", "ci_check": "Backend / lint"}],
            "typecheck_commands": [],
        },
        "recommended_skills": ["django-patterns"],
    }
    baseline.update(overrides)
    return {"purpose": "The billing API.", "baseline": baseline}


async def _no_policy(repo):
    return RepoPolicy()


@pytest.mark.parametrize("refresh_only", [False, True])
async def test_dispatch_shapes_the_profile_start(druks_db, monkeypatch, refresh_only):
    await connect_service(
        "github",
        identity={"app_id": "1", "slug": "druks-operator"},
        secrets={"private_key": "operator-pem", "webhook_secret": "hook-secret"},
    )
    repo = await _seed_repo()
    calls: list[dict] = []

    async def _start(cls, **kwargs):
        calls.append(kwargs)
        return "profile-run"

    monkeypatch.setattr(Profile, "start", classmethod(_start))

    run_id = await Profile.dispatch(repo, refresh_only=refresh_only)

    assert run_id == "profile-run"
    assert calls == [{"subject": repo, "repo_id": repo.id, "refresh_only": refresh_only}]


async def test_dispatch_refuses_before_start_without_github(druks_db, monkeypatch):
    repo = await _seed_repo()

    async def _start(cls, **kwargs):
        raise AssertionError("start must not be reached without a GitHub identity")

    monkeypatch.setattr(Profile, "start", classmethod(_start))

    with pytest.raises(ServiceNotConnectedError, match="github is not connected"):
        await Profile.dispatch(repo)


class TestProfileRun:
    async def test_persists_baseline_and_effective(self, druks_db, monkeypatch):
        await _seed_skills("django-patterns")
        repo = await _seed_repo()

        async def _profiler(*, repo: str):
            return _profiled()

        monkeypatch.setattr(SoftwareFactory, "repo_profiler", _profiler)
        monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_no_policy))

        await Profile().run(repo_id=repo.id)
        # The step commits on its own session. The identity-mapped `repo` is stale
        # across that boundary.
        await db_session().refresh(repo)

        assert repo.profile["baseline"]["languages"] == ["python"]
        assert repo.purpose == "The billing API."
        assert repo.effective_profile["verification"]["lint_commands"] == [
            {"command": "ruff check .", "ci_check": "Backend / lint"}
        ]

    async def test_keeps_a_typed_purpose(self, druks_db, monkeypatch):
        repo = await _seed_repo()

        async def _profiler(*, repo: str):
            # The edit route saves from another session. The loaded row does not change.
            await db_session().execute(
                update(ProjectRepo)
                .where(ProjectRepo.full_name == repo)
                .values(purpose="The web app")
                .execution_options(synchronize_session=False)
            )
            return _profiled()

        monkeypatch.setattr(SoftwareFactory, "repo_profiler", _profiler)
        monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_no_policy))

        await Profile().run(repo_id=repo.id)
        await db_session().refresh(repo)

        assert repo.purpose == "The web app"

    async def test_drops_skills_that_are_not_enabled(self, druks_db, monkeypatch):
        await _seed_skills("django-patterns", "retired-skill", disabled=("retired-skill",))
        repo = await _seed_repo()

        async def _profiler(*, repo: str):
            # The agent picked a disabled skill and one that was never real.
            return _profiled(
                recommended_skills=["django-patterns", "retired-skill", "made-up-skill"]
            )

        monkeypatch.setattr(SoftwareFactory, "repo_profiler", _profiler)
        monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_no_policy))

        await Profile().run(repo_id=repo.id)
        await db_session().refresh(repo)

        assert repo.profile["baseline"]["recommended_skills"] == ["django-patterns"]

    async def test_pinned_verification_replaces_the_detected_one(self, druks_db, monkeypatch):
        repo = await _seed_repo()

        async def _profiler(*, repo: str):
            return _profiled()

        async def _pinning_policy(repo):
            return RepoPolicy(verification=VerificationProfile(test_commands=("make test",)))

        monkeypatch.setattr(SoftwareFactory, "repo_profiler", _profiler)
        monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_pinning_policy))

        await Profile().run(repo_id=repo.id)
        await db_session().refresh(repo)

        # The pin replaces the whole verification section on the effective profile.
        assert repo.effective_profile["verification"]["test_commands"] == [
            {"command": "make test", "ci_check": None}
        ]
        assert repo.effective_profile["verification"]["lint_commands"] == []
        # The detected baseline stays underneath it.
        assert repo.profile["baseline"]["verification"]["lint_commands"] == [
            {"command": "ruff check .", "ci_check": "Backend / lint"}
        ]

    async def test_pinned_command_keeps_the_check_detected_for_it(self, druks_db, monkeypatch):
        repo = await _seed_repo()

        async def _profiler(*, repo: str):
            return _profiled()

        async def _pinning_policy(repo):
            return RepoPolicy(
                verification=VerificationProfile(test_commands=("pytest", "make e2e"))
            )

        monkeypatch.setattr(SoftwareFactory, "repo_profiler", _profiler)
        monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_pinning_policy))

        await Profile().run(repo_id=repo.id)
        await db_session().refresh(repo)

        assert repo.effective_profile["verification"]["test_commands"] == [
            {"command": "pytest", "ci_check": "Backend / tests"},
            {"command": "make e2e", "ci_check": None},
        ]


class TestRefreshOnly:
    async def test_skips_the_agent_and_reapplies_the_pin(self, druks_db, monkeypatch):
        repo = await _seed_repo()
        baseline = _profiled()["baseline"]
        await repo.set_profile(baseline=baseline, effective=baseline)

        async def _boom(*, repo: str):
            raise AssertionError("refresh_only must not call the repo profiler")

        async def _pinning_policy(repo):
            return RepoPolicy(verification=VerificationProfile(test_commands=("make test",)))

        monkeypatch.setattr(SoftwareFactory, "repo_profiler", _boom)
        monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_pinning_policy))

        await Profile().run(repo_id=repo.id, refresh_only=True)
        await db_session().refresh(repo)

        # The baseline stays as it was. Only the pin applies again.
        assert repo.profile["baseline"]["verification"]["test_commands"] == [
            {"command": "pytest", "ci_check": "Backend / tests"}
        ]
        assert repo.effective_profile["verification"]["test_commands"] == [
            {"command": "make test", "ci_check": None}
        ]


@pytest.mark.parametrize("has_setup_script", [True, False])
async def test_a_profile_builds_the_image_of_the_rig(druks_db, monkeypatch, has_setup_script):
    """The profile builds the image from the setup script of the default branch, for the
    machine that the operator chose. It keeps the rig that the build agent can ask for. A
    setup script that the default branch lacks fails the profile before any build. The
    agent runs the start script from its own work."""
    repo = await _seed_repo()
    repo.rig_machine = "hetzner-big"
    baseline = _profiled()["baseline"]
    await repo.set_profile(baseline=baseline, effective=baseline)
    folder = ".druks/software_factory"
    rig = Rig(
        setup=f"{folder}/setup.sh",
        start=f"{folder}/start.sh",
        env={"DATABASE_URL": "postgres://localhost/test"},
        size=Size(cpu=8, memory_gb=16),
    )
    scripts = {rig.setup: "apt-get install -y redis"} if has_setup_script else {}
    built = []

    async def _policy(repo):
        return RepoPolicy(rig=rig)

    async def _fetch_file(*, repo: str, path: str):
        return scripts.get(path)

    async def _build(sandbox, *, label: str, box: str):
        built.append((sandbox.script, sandbox.machine, label, box))
        return SimpleNamespace(id="template-1")

    monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_policy))
    monkeypatch.setattr(workflows, "fetch_file", _fetch_file)
    monkeypatch.setattr(Sandbox, "build", _build)

    if has_setup_script:
        await Profile().run(repo_id=repo.id, refresh_only=True)
        await db_session().refresh(repo)
        assert built == [
            (
                "apt-get install -y redis",
                "hetzner-big",
                f"acme/widget:{folder}/setup.sh",
                "software_factory.rig",
            )
        ]
        assert await BuildWorkspace.get_rig(SimpleNamespace(repo=repo.full_name)) == Sandbox(
            setup=f"{folder}/setup.sh",
            script="apt-get install -y redis",
            cpu=8,
            memory_gb=16,
            machine="hetzner-big",
        )
    else:
        with pytest.raises(AppConfigError, match="setup.sh"):
            await Profile().run(repo_id=repo.id, refresh_only=True)
        assert not built


async def test_a_rig_that_no_machine_fits_does_not_fail_the_profile(
    druks_db, monkeypatch, tmp_path
):
    repo = await _seed_repo()
    baseline = _profiled()["baseline"]
    await repo.set_profile(baseline=baseline, effective=baseline)
    settings = make_settings(
        tmp_path, sandbox={"machines": {"standard": {"provider": "exe"}}, "machine": "standard"}
    )

    async def _policy(repo):
        return RepoPolicy(
            rig=Rig(setup=".druks/software_factory/setup.sh", size=Size(cpu=8, memory_gb=16))
        )

    async def _fetch_file(*, repo: str, path: str):
        return "apt-get install -y redis"

    monkeypatch.setattr(RepoPolicy, "resolve", staticmethod(_policy))
    monkeypatch.setattr(workflows, "fetch_file", _fetch_file)
    monkeypatch.setattr(datastructures, "get_settings", lambda: settings)

    await Profile().run(repo_id=repo.id, refresh_only=True)

    await db_session().refresh(repo)
    assert repo.effective_profile["rig"]["cpu"] == 8


async def test_the_doctor_names_each_repo_whose_rig_no_machine_fits(
    druks_db, monkeypatch, tmp_path
):
    project = await Project.create(name="Acme")
    for name, cpu, memory_gb, rig_machine in (
        ("acme/small", 4, 8, ""),
        ("acme/large", 32, 64, ""),
        # The operator's choice runs the rig, whatever its size.
        ("acme/chosen", 32, 64, "big"),
    ):
        repo = await ProjectRepo.create(
            project_id=project.id, full_name=name, rig_machine=rig_machine
        )
        rig = {"setup": "setup.sh", "cpu": cpu, "memory_gb": memory_gb}
        await repo.set_profile(baseline={}, effective={"rig": rig})
    settings = make_settings(
        tmp_path,
        sandbox={
            "machines": {
                "standard": {"provider": "exe"},
                "big": {"provider": "exe", "cpu": 8, "memory_gb": 16},
            },
            "machine": "standard",
        },
    )
    monkeypatch.setattr(models, "get_settings", lambda: settings)

    result = await check_rig_machines()

    assert not result.ok
    assert result.detail == (
        "acme/large: No machine fits the box software_factory.rig at 32 cpu and 64 GB. The "
        "machines are: standard (exe, no size), big (exe, 8 cpu, 16 GB). Ask for a smaller "
        "size, or add a machine that fits."
    )
