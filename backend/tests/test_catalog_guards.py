"""A read of the registry that stays in a module that only describes what it finds gives an
empty list, with no error, in a process that holds no app. These tests keep the catalog whole
and the registry with the modules that run what they find there."""

import ast
import inspect
import re
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path

import druks
import pytest
from druks import registry
from druks.apps import App
from druks.browser import BrowserSession
from druks.catalog import records
from druks.chat.app import Chat
from druks.chat.bots.base import Bot
from druks.exceptions import RegistryUnavailableError
from druks.manifests import spec
from druks.registry import get_app
from druks.services import Service
from druks.ui.page import PageRoute
from druks.webhooks import Webhook
from druks.workflows import Instruction, Workflow
from pydantic import BaseModel

DRUKS = Path(druks.__file__).parent

# Each module that reads the registry, and what it runs there.
RUNS_WHAT_IT_FINDS = {
    "api/runs.py": "the subject of a run that a person retries finds its row",
    "api/server.py": "each app starts",
    "apps/loader.py": "the loader",
    "catalog/writer.py": "the writer describes what is loaded",
    "chat/pages.py": "a service gives the address that installs it",
    "chat/routes.py": "an app checks and saves a setting, and a service says that it is connected",
    "chat/service.py": "a Bot gives its prompt, and a record finds a row by name",
    "cli.py": "the command line reads what is loaded",
    "core/routes.py": "a service makes its manifest or its package",
    "core/tasks.py": "a service asks its provider for its access",
    "database.py": "the models of each app",
    "doctor.py": "the checks of each app",
    "durable/datastructures.py": "a subject finds its own app",
    "durable/models.py": "a run finds the workflow that it runs",
    "durable/reads.py": "an app draws the question of its run",
    "manifests/actions.py": "the runtime of the files",
    "manifests/check/installation.py": "the check of a file reads what Python declares",
    "manifests/check/pipeline.py": "the check of a file loads the services that it names",
    "manifests/datastructures.py": "a card watches a resource of its service",
    "manifests/definitions.py": "the workflows that the files of a release declare",
    "manifests/loader.py": "the loader of the files",
    "manifests/models.py": "a row finds its own app",
    "manifests/spec.py": "the check and the loader ask for the service that types a field",
    "manifests/starts.py": "the runtime of the files",
    "manifests/steps.py": "the runtime of the files",
    "manifests/tables.py": "the tables of the App files",
    "manifests/watchers.py": "the runtime of the files",
    "manifests/workflow_body.py": "the runtime of the files",
    "mcp/models.py": "a service makes the header of its login",
    "mcp/server.py": "the tools are made from the routes of the apps",
    "models.py": "a model finds its own app",
    "prompts/resolver.py": "the templates of each app",
    "sandbox/templates.py": "the sandbox of each workflow",
    "secrets/models.py": "a service names the facts of its sign-in",
    "services/base.py": "the services",
    "services/oauth.py": "a service reads its grant",
    "services/routes.py": "a service connects",
    "signals.py": "an event checks and restores the values of its fields",
    "skills/install.py": "a service downloads a repository",
    "skills/subscribers.py": "a service gives its host",
    "user_settings/routes.py": "an app and a workflow check and save a setting",
    "webhooks/base.py": "the webhooks",
    "webhooks/router.py": "the webhooks",
    "workflows.py": "the workflows",
}
# The modules of these that also read the ambient session. ruff exempts a module from both
# rules at once, so a module of the list above could begin to.
READS_THE_SESSION_TOO = {
    "chat/pages.py",
    "core/tasks.py",
    "database.py",
    "durable/datastructures.py",
    "models.py",
    "services/base.py",
    "skills/subscribers.py",
    "workflows.py",
}
# What an app holds: ruff cannot name an attribute of an object.
HELD_BY_AN_APP = re.compile(
    r"\.(workflows|instructions)\.all\(|\.(page_routes|browser_sessions)\.(all|get|register)\("
)


def list_registry_readers() -> set[str]:
    """Each name of ``druks.registry`` that gives a class of an app, a service or an event."""
    return {
        name
        for name, value in vars(registry).items()
        # ``get_definitions`` and ``get_pinned`` say which release the process or the caller
        # works on.
        if (
            inspect.isfunction(value)
            and name.startswith(("get_", "iter_"))
            and name not in ("get_definitions", "get_pinned")
        )
        # The events are a dict. A channel belongs to the installation and no app brings one.
        or (name.endswith("_registry") and name != "channel_registry")
    }


def list_imports(path: Path) -> Iterator[str]:
    """The full name of each thing that the module at ``path`` takes from ``druks.registry``
    or from ``druks.db``."""
    package = ["druks", *path.relative_to(DRUKS).parent.parts]
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            above = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*above, *filter(None, [node.module])])
            yield from (f"{module}.{each.name}" for each in node.names)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            # ``from druks import registry``
            yield f"druks.{node.value.id}.{node.attr}"


def list_modules() -> Iterator[tuple[str, Path]]:
    for path in sorted(DRUKS.rglob("*.py")):
        module = path.relative_to(DRUKS)
        if module.parts[0] not in ("migrations", "contrib") and module.name != "testing.py":
            yield str(module), path


def test_only_the_modules_that_run_what_they_find_read_the_registry():
    readers = {f"druks.registry.{name}" for name in list_registry_readers()}

    found = {module for module, path in list_modules() if readers & {*list_imports(path)}}

    assert found - {"registry.py"} == RUNS_WHAT_IT_FINDS.keys()


def test_only_those_modules_read_what_an_app_holds():
    found = {module for module, path in list_modules() if HELD_BY_AN_APP.search(path.read_text())}

    allowed = {*RUNS_WHAT_IT_FINDS, "registry.py", "apps/base.py", "browser/sessions.py"}
    # A page that an app declares goes into the app.
    allowed.add("ui/page.py")
    # The worker makes the pages of an App file, and each of them gets the class of the app.
    allowed |= {
        f"manifests/{name}.py" for name in ("forms", "overview", "pages", "reads", "row_pages")
    }
    assert found <= allowed


def test_a_module_that_reads_the_registry_does_not_begin_to_read_the_ambient_session():
    sessions = {"druks.db.db_session", "druks.database.db_session"}

    found = {
        module
        for module, path in list_modules()
        if module in RUNS_WHAT_IT_FINDS and sessions & {*list_imports(path)}
    }

    # This module defines it.
    assert found | {"database.py"} == READS_THE_SESSION_TOO


def test_ruff_bans_each_reader_of_the_registry():
    config = tomllib.loads((DRUKS.parent.parent / "pyproject.toml").read_text())
    banned = config["tool"]["ruff"]["lint"]["flake8-tidy-imports"]["banned-api"]

    names = {name.removeprefix("druks.registry.") for name in banned if ".registry." in name}

    assert names == list_registry_readers()


# What the catalog holds of each public name of the classes that an app, a service or Druks
# declares: a field, a property or a method of a record, or a kind of record.
DESCRIBED = {
    App: {
        "name": (records.AppRecord, "name"),
        "title": (records.AppRecord, "title"),
        "icon": (records.AppRecord, "icon"),
        "description": (records.AppRecord, "description"),
        "builtin": (records.AppRecord, "builtin"),
        "has_app_file": (records.AppRecord, "has_app_file"),
        "frontend_dist": (records.AppRecord, "has_frontend"),
        "navigation": (records.AppRecord, "navigation"),
        "navigation_pages": (records.AppRecord, "navigation"),
        "settings_model": (records.AppRecord, "settings"),
        "table_prefix": (records.AppRecord, "tables"),
        "pages": (records.PageRecord, "key"),
        "page_routes": (records.PageRecord, "key"),
        "operations": (records.OperationRecord, "key"),
        "subjects": (records.SubjectRecord, "key"),
        "subjects_by_type": (records.SubjectRecord, "key"),
        "workflows": (records.WorkflowRecord, "key"),
        "instructions": (records.InstructionRecord, "key"),
        "bot": (records.BotRecord, "key"),
        "browser_sessions": (records.BrowserSessionRecord, "key"),
    },
    Workflow: {
        "kind": (records.WorkflowRecord, "kind"),
        "app": (records.WorkflowRecord, "app"),
        "manifest": (records.WorkflowRecord, "manifest"),
        "subject": (records.WorkflowRecord, "subject_type"),
        "every": (records.WorkflowRecord, "every"),
        "dispatch": (records.WorkflowRecord, "has_dispatch"),
        "Settings": (records.WorkflowRecord, "settings"),
        "get_label": (records.WorkflowRecord, "label"),
        "get_subject_label": (records.WorkflowRecord, "subject_label"),
        "watcher": (records.WatcherRecord, "manifest"),
    },
    Instruction: {
        "id": (records.InstructionRecord, "id"),
        "app": (records.InstructionRecord, "app"),
        "name": (records.InstructionRecord, "name"),
        "description": (records.InstructionRecord, "description"),
        "timeout": (records.InstructionRecord, "timeout"),
    },
    Bot: {
        "id": (records.BotRecord, "id"),
        "app": (records.BotRecord, "app"),
        "access": (records.BotRecord, "access"),
        "name": (records.BotRecord, "name"),
        "description": (records.BotRecord, "description"),
        "timeout": (records.BotRecord, "timeout"),
        "user_tools": (records.BotRecord, "user_tools"),
        "admin_tools": (records.BotRecord, "admin_tools"),
    },
    PageRoute: {
        "key": (records.PageRecord, "key"),
        "name": (records.PageRecord, "name"),
        "label": (records.PageRecord, "label"),
        "route": (records.PageRecord, "route"),
        "path": (records.PageRecord, "route"),
        "parent": (records.PageRecord, "parent"),
        "children": (records.PageRecord, "parent"),
        "order": (records.PageRecord, "order"),
        "subject": (records.PageRecord, "subject_type"),
        "subject_type": (records.PageRecord, "subject_type"),
        "is_static": (records.PageRecord, "parameters"),
        "parameters": (records.PageRecord, "parameters"),
        "get_path": (records.PageRecord, "get_path"),
        "match_key": (records.PageRecord, "match_key"),
    },
    Service: {
        "slug": (records.ServiceRecord, "slug"),
        "title": (records.ServiceRecord, "title"),
        "description": (records.ServiceRecord, "description"),
        "docs": (records.ServiceRecord, "docs"),
        "host": (records.ServiceRecord, "host"),
        "mcp_host": (records.ServiceRecord, "mcp_host"),
        "secret_kind": (records.ServiceRecord, "secret_kind"),
        "fields": (records.ServiceRecord, "has_card_fields"),
        "Authentication": (records.ServiceRecord, "auth"),
    },
    Service.Authentication: {
        "api_key": (records.ServiceAuth, "api_key"),
        "jwt": (records.ServiceAuth, "jwt"),
        "oauth": (records.ServiceAuth, "oauth"),
        "sign_in": (records.ServiceAuth, "sign_in"),
    },
    Webhook: {},
    BrowserSession: {
        "name": (records.BrowserSessionRecord, "name"),
        "app": (records.BrowserSessionRecord, "app"),
        "site": (records.BrowserSessionRecord, "site"),
    },
}
# What only a process that runs the class needs.
NOT_IN_THE_CATALOG = {
    App: {
        "capability_modules",
        "checks",
        "clear_cached",
        "configured_settings",
        "discover",
        "get_cached",
        "get_data_dir",
        "get_routers",
        "get_statuses_for_subjects",
        "get_workflow",
        "migrations_dir",
        "on_startup",
        "override_setting",
        "package",
        "package_dir",
        "prefix_tables",
        "read_ask",
        "routers",
        "set_cached",
        "settings",
    },
    Workflow: {
        "abstract",
        "announce",
        "answer",
        "cancel",
        "exec",
        "get_cost",
        "get_declaration",
        "get_duration",
        "get_prompt_context",
        "is_of_file",
        "journal_class",
        "open_conversation",
        "override_setting",
        "replace",
        "report",
        "require_start_confirmation",
        "review",
        "run",
        "run_multistep",
        "sandbox",
        "settings",
        "sleep",
        "start",
        "steps_reuse_sandbox",
        "wait",
        "workflow_id",
        "workspace_class",
    },
    Instruction: {
        "after_agent",
        "allow_rig",
        "browser",
        "browser_client",
        "contract",
        "get",
        "get_config",
        "get_prompt_template",
        "identify",
        "include_mcp",
        "include_plugins",
        "prompt",
        "prompt_text",
        "register",
        "secrets",
        "skills",
        "wake_runs_waiting_for_provider",
    },
    Bot: {"prompt"},
    PageRoute: {"check", "child", "function", "module"},
    # A service, its authentication and a webhook are code that talks to a provider, so the
    # test leaves out each method of them.
    Service: {
        "abstract",
        "manifest",
        "preview_inputs",
        "required",
        "resources",
        "settings_model",
        "webhook_secret_stored_in",
    },
    Service.Authentication: {"service"},
    Webhook: {"abstract", "category", "data", "path", "pattern", "provider"},
    BrowserSession: {
        "cdp",
        "get_status",
        "headless",
        "is_multi_site",
        "persist",
        "pinchtab",
        "playwright",
        "read_only",
        "sandbox",
    },
}


def list_public_names(declaration: type) -> set[str]:
    names = set()
    for base in declaration.__mro__:
        if base.__module__.partition(".")[0] == "druks":
            names |= base.__dict__.keys() | inspect.get_annotations(base).keys()
    if declaration is PageRoute:
        # A page is an object, and it gets most of its names when it is made.
        names |= vars(get_app("field_notes").pages()[0]).keys()
    if declaration in (Service, Service.Authentication, Webhook):
        methods = (classmethod, staticmethod)
        names = {
            name
            for name in names
            if not inspect.isfunction(method := inspect.getattr_static(declaration, name, None))
            and not isinstance(method, methods)
        }
    return {name for name in names if not name.startswith("_")}


@pytest.mark.parametrize("declaration", DESCRIBED, ids=lambda declaration: declaration.__name__)
def test_each_public_name_is_in_the_catalog_or_is_named_as_left_out(declaration):
    described = DESCRIBED[declaration]
    left_out = NOT_IN_THE_CATALOG[declaration]

    assert not described.keys() & left_out
    assert list_public_names(declaration) == described.keys() | left_out
    for record, name in described.values():
        assert name in record.model_fields or hasattr(record, name)


def test_a_record_of_a_file_holds_the_whole_file():
    held = [
        records.AppRecord.model_fields["manifest"],
        records.WorkflowRecord.model_fields["manifest"],
        records.WatcherRecord.model_fields["manifest"],
    ]
    kinds = " ".join(str(field.annotation) for field in held)
    for kind in (spec.App, spec.AppWorkflow, spec.Workflow, spec.Watcher):
        assert f"spec.{kind.__name__}" in kinds

    parts = [spec.Part]
    for part in parts:
        parts.extend(part.__subclasses__())
        # A dump of a part leaves out neither of these silently.
        assert not part.__private_attributes__, part
        assert not [name for name, field in part.model_fields.items() if field.exclude], part


@pytest.fixture
def sealed(monkeypatch) -> None:
    monkeypatch.setattr(registry, "_is_sealed", False)
    registry.seal()


def read_all_ways(name: str) -> Iterator[Callable[[], object]]:
    """Each way to read the function or the registry ``name`` of ``druks.registry``."""
    reader = getattr(registry, name)
    if inspect.isfunction(reader):
        yield lambda: reader(*("field_notes" for _ in inspect.signature(reader).parameters))
        return
    yield lambda: reader.get("field_notes")
    yield lambda: "field_notes" in reader
    yield lambda: len(reader)
    if isinstance(reader, registry.EventRegistry):
        yield lambda: reader["field_notes"]
        yield lambda: list(reader)
    else:
        yield reader.all
    if isinstance(reader, registry.ServiceRegistry):
        yield from (
            reader.declared,
            reader.list_sign_in_services,
            reader.list_granted_account_services,
        )


@pytest.mark.parametrize("name", sorted(list_registry_readers()))
def test_a_sealed_process_cannot_read_what_the_installation_brings(sealed, name):
    for read in read_all_ways(name):
        with pytest.raises(RegistryUnavailableError):
            read()


def test_a_sealed_process_still_declares_and_reads_the_channels(sealed, declared_services):
    class Sealed(Service):
        slug = "sealed_service"

    class Noted(BaseModel):
        pass

    assert registry.event_registry.register("sealed.noted", Noted) is Noted
    assert registry.event_registry.register("sealed.noted", BaseModel) is Noted
    del registry.event_registry._registered["sealed.noted"]
    assert registry.service_registry._items["sealed_service"] is Sealed
    assert registry.find_declaring_app("druks.chat.routes") is Chat
    assert registry.channel_registry.all()
