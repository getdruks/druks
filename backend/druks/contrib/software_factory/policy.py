from typing import Annotated, Literal

from pydantic import BaseModel, Field

from druks.apps.config import resolve_app_config
from druks.prompts import render_prompt
from druks.sandbox.datastructures import Profile

GateValue = Literal["human", "none"]
PlanGate = Literal["human", "machine", "machine_then_human", "adaptive"]
CONFIG_FOLDER = ".druks/software_factory/"
# A script of the config folder. A push to that folder profiles the repo again, which
# builds a new image for a changed script.
Script = Annotated[str, Field(pattern=r"^\.druks/software_factory/\w[\w.-]*$")]
VariableName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]


class Gates(BaseModel):
    # Each approval gate's routing, grouped so that config.yml reads them apart from
    # on_approval. None defers to the defaults that RepoPolicy's gate methods resolve.
    model_config = {"frozen": True, "extra": "forbid"}

    plan_approval: PlanGate | None = None
    implementation_approval: GateValue | None = None


class Size(BaseModel):
    model_config = {"frozen": True, "extra": "forbid"}

    cpu: int = Field(ge=1)
    memory_gb: int = Field(ge=1)


class Rig(BaseModel):
    """The rig of a repo: the second, bigger box that the build agent runs the repo's
    heavy commands on."""

    model_config = {"frozen": True, "extra": "forbid"}

    # The script that installs what the repo's commands need. Druks builds the image of the
    # rig from it, once for each version of the script.
    setup: Script
    # The script that the build agent runs on the rig before the commands. It starts the
    # services that the commands need to find running. It also syncs the dependencies.
    # The agent runs it from its own work, as it runs the tests.
    start: Script | None = None
    # Druks sets these when the rig boots. They are not secrets, because Druks reads them
    # from the repo.
    env: dict[VariableName, str] = Field(default_factory=dict)
    # The size picks the rig's machine. None runs the rig on the default machine.
    size: Size | None = None


class VerificationProfile(BaseModel):
    model_config = {"frozen": True, "extra": "forbid"}

    test_commands: tuple[str, ...] = ()
    lint_commands: tuple[str, ...] = ()
    typecheck_commands: tuple[str, ...] = ()

    def get_commands(self, *, detected: dict) -> dict:
        """These commands, each paired with the CI check the profiler detected for it."""
        checks = {
            entry["command"]: entry["ci_check"]
            for entries in detected.values()
            for entry in entries
        }
        return {
            key: [{"command": command, "ci_check": checks.get(command)} for command in commands]
            for key, commands in (
                ("test_commands", self.test_commands),
                ("lint_commands", self.lint_commands),
                ("typecheck_commands", self.typecheck_commands),
            )
        }


class RepoPolicy(BaseModel):
    """The operator's ``.druks/software_factory/config.yml``, validated whole so that a
    misspelled key fails loudly at resolution."""

    model_config = {"frozen": True, "extra": "forbid"}

    gates: Gates = Field(default_factory=Gates)
    sandbox: Profile = Field(default_factory=Profile)
    on_approval: Literal["merge", "none"] = "none"
    delete_branch: bool = True
    # The verification commands that the operator pins. With None, the commands that the
    # repo profiler detected stand. An explicit profile, even an empty one, replaces them.
    verification: VerificationProfile | None = None
    # None runs the commands of a build on the agent's own sandbox.
    rig: Rig | None = None

    @classmethod
    async def resolve(cls, repo: str | None) -> "RepoPolicy":
        return await resolve_app_config("software_factory", repo=repo, model=cls)

    def plan_approval_gate(self, workflow_setting: PlanGate) -> PlanGate:
        return self.gates.plan_approval or workflow_setting

    def implementation_approval_gate(self) -> GateValue:
        return self.gates.implementation_approval or "human"

    async def verification_block(self, *, profile: dict, repo: str | None) -> str:
        # The verification guidance for the agent holds the profile's effective commands,
        # the sandbox env keys of this repo, and its rig. ``profile`` is {} until the repo
        # profiler has run. The no-commands branch then carries the guardrail against
        # invented commands.
        verification = profile.get("verification") or {}
        sections = [
            {"label": "Lint", "command_entries": verification.get("lint_commands", [])},
            {
                "label": "Typecheck",
                "command_entries": verification.get("typecheck_commands", []),
            },
            {"label": "Tests", "command_entries": verification.get("test_commands", [])},
        ]
        body = await render_prompt(
            "software_factory/verification_block.md",
            repo=repo,
            sections=sections,
            has_commands=any(section["command_entries"] for section in sections),
            rig=self.rig,
            sandbox_env_keys=sorted(self.sandbox.env),
        )
        return body.rstrip() + "\n"
