from types import SimpleNamespace

import pytest
from druks.apps.config import resolve_app_config
from druks.apps.exceptions import AppConfigError
from druks.apps.fetcher import fetch_file
from druks.contrib.software_factory.models import Project, ProjectRepo
from druks.contrib.software_factory.policy import RepoPolicy
from druks.contrib.software_factory.workflows import Build
from druks.durable.engine import configure_engine
from druks.prompts.resolver import _resolve_override
from druks.services.github.exceptions import GitHubAppNotInstalledError
from druks.testing import make_settings
from pydantic import ValidationError

REPO = "acme/widget"
ORG_DRUKS = "acme/.druks"


def _fake_fetch(monkeypatch, files: dict[tuple[str, str], str]):
    """Patch the resolver's fetch with an in-memory remote. Return the log of the
    (repo, path) calls, in the order of the fetches."""
    calls: list[tuple[str, str]] = []

    async def fetch(*, repo: str, path: str) -> str | None:
        calls.append((repo, path))
        return files.get((repo, path))

    monkeypatch.setattr("druks.apps.config.fetch_file", fetch)
    return calls


class TestResolveAppConfig:
    async def test_only_the_repo_tier_is_fetched(self, monkeypatch):
        """The config has no org-wide .druks tier. One repo gives one file and one fetch."""
        calls = _fake_fetch(
            monkeypatch,
            {(REPO, ".druks/software_factory/config.yml"): "sandbox:\n  image: repo-image\n"},
        )
        policy = await RepoPolicy.resolve(REPO)
        assert policy.sandbox.image == "repo-image"
        assert calls == [(REPO, ".druks/software_factory/config.yml")]

    async def test_unknown_key_fails_loudly(self, monkeypatch):
        """A misspelled key raises AppConfigError at resolution. Druks never ignores it."""
        _fake_fetch(
            monkeypatch, {(REPO, ".druks/software_factory/config.yml"): "verficiation: {}\n"}
        )
        with pytest.raises(AppConfigError, match="invalid software_factory config"):
            await RepoPolicy.resolve(REPO)

    async def test_no_file_yields_defaults(self, monkeypatch):
        _fake_fetch(monkeypatch, {})
        policy = await RepoPolicy.resolve(REPO)
        assert policy == RepoPolicy()

    async def test_repo_none_skips_fetching_entirely(self, monkeypatch):
        calls = _fake_fetch(monkeypatch, {})
        await resolve_app_config("software_factory", repo=None, model=RepoPolicy)
        assert calls == []


class TestFetchFile:
    """The shared ``.druks`` fetcher caches a 404 as no file. Other errors propagate."""

    def _wire(self, monkeypatch, tmp_path, github):
        settings = make_settings(tmp_path)
        monkeypatch.setattr("druks.apps.fetcher.get_settings", lambda: settings)

        async def _client(repo):
            return github

        monkeypatch.setattr("druks.services.github.Github.get_client", _client)

    async def test_404_is_cached_as_empty(self, monkeypatch, tmp_path):
        fetches = []

        class _GitHub:
            async def get_file_content(self, repo, path):
                fetches.append((repo, path))
                return None

        self._wire(monkeypatch, tmp_path, _GitHub())
        assert await fetch_file(repo=REPO, path=".druks/software_factory/config.yml") is None
        assert await fetch_file(repo=REPO, path=".druks/software_factory/config.yml") is None
        assert len(fetches) == 1

    async def test_fetch_error_propagates(self, monkeypatch, tmp_path):
        class _GitHub:
            async def get_file_content(self, repo, path):
                raise RuntimeError("github down")

        self._wire(monkeypatch, tmp_path, _GitHub())
        with pytest.raises(RuntimeError, match="github down"):
            await fetch_file(repo=REPO, path=".druks/software_factory/config.yml")

    async def test_a_repo_the_app_cannot_reach_has_no_file(self, monkeypatch, tmp_path):
        # The prompt-override lookup probes ``<owner>/.druks``. An org can have no such repo.
        settings = make_settings(tmp_path)
        monkeypatch.setattr("druks.apps.fetcher.get_settings", lambda: settings)

        async def _client(repo):
            raise GitHubAppNotInstalledError(repo, app="example-app")

        monkeypatch.setattr("druks.services.github.Github.get_client", _client)

        assert await fetch_file(repo="acme/.druks", path="prompts/x.md") is None


class TestAppPromptOverridePaths:
    """Unlike SoftwareFactory's config.yml, prompt overrides keep the org-then-repo tiering."""

    async def test_repo_app_dir_checked_before_org(self, monkeypatch):
        """``software_factory/build/*`` resolves via the repo's
        ``.druks/software_factory/prompts/...`` first, then the org's app dir."""
        calls: list[tuple[str, str]] = []

        async def fetch(*, repo: str, path: str) -> str | None:
            calls.append((repo, path))
            return None

        monkeypatch.setattr("druks.prompts.resolver.fetch_file", fetch)
        body = await _resolve_override("software_factory/build/implement.md", repo=REPO)
        assert body is None
        assert calls == [
            (REPO, ".druks/software_factory/prompts/build/implement.md"),
            (ORG_DRUKS, "software_factory/prompts/build/implement.md"),
        ]

    async def test_repo_app_dir_wins(self, monkeypatch):
        async def fetch(*, repo: str, path: str) -> str | None:
            if (repo, path) == (REPO, ".druks/software_factory/prompts/build/implement.md"):
                return "tuned"
            return None

        monkeypatch.setattr("druks.prompts.resolver.fetch_file", fetch)
        assert await _resolve_override("software_factory/build/implement.md", repo=REPO) == "tuned"


class TestLoadPolicyAndProfile:
    """The build resolves its policy and profile once, live, from the repo's config and
    its profiled facts. The @step runs through a pass-through. The test then needs no
    DBOS runtime."""

    @pytest.fixture(autouse=True)
    async def _passthrough_step(self, monkeypatch, druks_db):
        configure_engine(await druks_db.connection())

        async def _run_step(_options, function):
            return await function()

        monkeypatch.setattr("druks.workflows.DBOS.run_step_async", _run_step)
        yield
        configure_engine(None)

    async def test_resolves_live(self, druks_db, monkeypatch):
        async def _live(cls, repo):
            return RepoPolicy.model_validate({"sandbox": {"image": "live"}})

        monkeypatch.setattr(RepoPolicy, "resolve", classmethod(_live))
        # A build runs only for a registered repo. The new repo has no profile yet.
        project = await Project.create(name="Acme")
        await ProjectRepo.create(project_id=project.id, full_name=REPO)
        flow = Build()
        flow.input = Build._run_input_model()
        flow.subject = SimpleNamespace(repo=REPO)

        resolved = await flow._load_policy_and_profile()
        assert RepoPolicy.model_validate(resolved["policy"]).sandbox.image == "live"
        assert resolved["profile"] == {}


class TestPolicyKeysParsing:
    async def test_full_policy_yaml_round_trips(self, monkeypatch):
        """The full policy vocabulary parses from one config.yml."""
        _fake_fetch(
            monkeypatch,
            {
                (REPO, ".druks/software_factory/config.yml"): (
                    "gates:\n"
                    "  plan_approval: machine\n"
                    "  implementation_approval: none\n"
                    "on_approval: merge\n"
                    "delete_branch: false\n"
                    "verification:\n"
                    "  test_commands: [make test]\n"
                    "rig:\n"
                    "  setup: .druks/software_factory/setup.sh\n"
                    "  start: .druks/software_factory/start.sh\n"
                    "  env: {DATABASE_URL: postgres://localhost/test}\n"
                    "  machine: big\n"
                ),
            },
        )
        policy = await RepoPolicy.resolve(REPO)
        assert policy.rig.model_dump() == {
            "setup": ".druks/software_factory/setup.sh",
            "start": ".druks/software_factory/start.sh",
            "env": {"DATABASE_URL": "postgres://localhost/test"},
            "machine": "big",
        }
        assert policy.gates.plan_approval == "machine"
        assert policy.gates.implementation_approval == "none"
        assert policy.on_approval == "merge"
        assert policy.delete_branch is False
        assert policy.verification.test_commands == ("make test",)

    @pytest.mark.parametrize("plan_gate", ["human", "machine", "machine_then_human"])
    async def test_every_plan_gate_value_parses(self, monkeypatch, plan_gate):
        _fake_fetch(
            monkeypatch,
            {
                (
                    REPO,
                    ".druks/software_factory/config.yml",
                ): f"gates: {{plan_approval: {plan_gate}}}\n"
            },
        )
        policy = await RepoPolicy.resolve(REPO)
        assert policy.gates.plan_approval == plan_gate

    @pytest.mark.parametrize("workflow_setting", ["human", "machine", "machine_then_human"])
    async def test_declared_plan_gate_overrides_each_workflow_setting(
        self, monkeypatch, workflow_setting
    ):
        _fake_fetch(
            monkeypatch,
            {(REPO, ".druks/software_factory/config.yml"): "gates: {plan_approval: machine}\n"},
        )
        policy = await RepoPolicy.resolve(REPO)
        assert policy.plan_approval_gate(workflow_setting) == "machine"

    async def test_legacy_none_plan_gate_fails_loudly(self, monkeypatch):
        _fake_fetch(
            monkeypatch,
            {(REPO, ".druks/software_factory/config.yml"): "gates: {plan_approval: none}\n"},
        )
        with pytest.raises(AppConfigError, match="invalid software_factory config"):
            await RepoPolicy.resolve(REPO)

    async def test_absent_verification_key_means_no_pin(self, monkeypatch):
        _fake_fetch(
            monkeypatch, {(REPO, ".druks/software_factory/config.yml"): "on_approval: none\n"}
        )
        policy = await RepoPolicy.resolve(REPO)
        assert not policy.verification

    async def test_unknown_gate_value_fails_loudly(self, monkeypatch):
        _fake_fetch(
            monkeypatch,
            {
                (
                    REPO,
                    ".druks/software_factory/config.yml",
                ): "gates: {implementation_approval: agent}\n"
            },
        )
        with pytest.raises(AppConfigError, match="invalid software_factory config"):
            await RepoPolicy.resolve(REPO)

    async def test_gates_default_to_inherit(self, monkeypatch):
        """Absent gates use the workflow plan setting and human implementation approval."""
        _fake_fetch(monkeypatch, {})
        policy = await RepoPolicy.resolve(REPO)
        assert not policy.gates.plan_approval
        assert policy.implementation_approval_gate() == "human"
        assert policy.plan_approval_gate("human") == "human"
        assert policy.plan_approval_gate("machine") == "machine"
        assert policy.plan_approval_gate("machine_then_human") == "machine_then_human"


@pytest.mark.parametrize(
    "rig",
    [
        {"start": ".druks/software_factory/start.sh"},
        {"setup": "scripts/setup.sh"},
        {"setup": ".druks/software_factory/../../setup.sh"},
        {"setup": ".druks/software_factory/setup.sh", "env": {"NOT-A-NAME": "1"}},
        # A rig names its machine and takes no size.
        {"setup": ".druks/software_factory/setup.sh", "size": {"cpu": 8, "memory_gb": 16}},
    ],
)
def test_a_rig_that_druks_cannot_build_is_refused(rig):
    with pytest.raises(ValidationError) as raised:
        RepoPolicy.model_validate({"rig": rig})
    # The policy knows the rig key. The error names a field inside the rig.
    [error] = raised.value.errors()
    assert error["loc"][0] == "rig"
    assert len(error["loc"]) > 1
