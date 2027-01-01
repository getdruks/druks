from dataclasses import dataclass, field
from types import ModuleType

from starlette.routing import BaseRoute

from druks.app_server import constants
from druks.apps import App
from druks.registry import Registry
from druks.workflows import Workflow


@dataclass(frozen=True)
class AppServerDeclaration:
    """What web declared of one app server. With no app server, ``manifest`` is None and web has
    nothing of one."""

    manifest: dict | None = None
    apps: list[type[App]] = field(default_factory=list)
    # The workflows, the instructions and the webhooks that are in the registries of the
    # installation. An app holds its own workflows and instructions.
    workflows: list[type[Workflow]] = field(default_factory=list)
    instructions: list = field(default_factory=list)
    webhooks: list = field(default_factory=list)
    routes: list[BaseRoute] = field(default_factory=list)


@dataclass(frozen=True)
class WebState:
    """What a switch to another app server changes in web, as it was before the switch."""

    # The address, the release and the secret of the client. None before the first app server.
    client_target: tuple[str, str, bytes] | None
    declaration: AppServerDeclaration
    registries: dict[Registry, list]
    routes: list[BaseRoute]
    modules: dict[str, ModuleType]
    openapi: tuple[dict, dict]


@dataclass(frozen=True)
class TablePlan:
    """The changes of the tables that an install runs, after each check of them."""

    # A change in which Squawk found a risk has the kind ``change``.
    changes: list[dict]
    migrations: list[dict]
    core_revisions: dict[str, str]
    apps_to_move: set[str]

    @property
    def needs_hold(self) -> bool:
        """Whether the app server of before cannot serve while core runs this."""
        return any(change["kind"] not in constants.SAFE_KINDS for change in self.changes) or any(
            # Core does not know what a migration does.
            migration["changes"]
            for migration in self.migrations
        )

    @property
    def statements(self) -> list[str]:
        return [
            *(statement for change in self.changes for statement in change["sql"]),
            *(
                statement
                for migration in self.migrations
                for statement in [*migration["new"], *migration["changes"]]
            ),
        ]
