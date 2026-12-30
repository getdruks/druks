"""Load the apps and the manifest files of a release in the app server."""

import logging
import tempfile
from importlib.metadata import entry_points
from pathlib import Path
from typing import get_type_hints

from dbos._dbos import _get_or_create_dbos_registry
from pydantic import BaseModel, TypeAdapter
from sqlalchemy.orm import configure_mappers

from druks import registry
from druks.apps import App, AppSettings
from druks.apps.loader import collect_error, discover_apps, load_installed_apps
from druks.apps.settings import field_kind
from druks.manifests.actions import get_checked_inputs, get_start_operation
from druks.manifests.exceptions import ManifestError
from druks.manifests.pages import list_form_types
from druks.manifests.spec import list_user_sign_ins
from druks.manifests.steps import list_sign_in_events
from druks.manifests.workflow_pages import list_text_outputs
from druks.services.base import Connection, ScopedService
from druks.settings import configure_settings, get_settings
from druks.user_settings.schemas import SettingsFieldResponse
from druks.workflows import Workflow

from . import requests
from .exceptions import AppRefusedError, FilesRefusedError

logger = logging.getLogger(__name__)


def load_files(files: dict[str, str], disabled_apps: list[str]) -> dict:
    """Load every app of the installation but ``disabled_apps`` together with ``files``, the
    text of each manifest file by its name, and return the manifest of the app server. An app that
    fails is in the manifest with its error. ``FilesRefusedError`` when the files do not load.
    Python cannot unload a class, so a process calls this once."""
    # The app server has no druks.toml.
    tables = {name: {"enabled": False} for name in disabled_apps}
    configure_settings(get_settings().model_copy(update={"apps": tables}))
    errors: dict[str, Exception] = {}
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        for file_name, text in files.items():
            (folder / file_name).write_text(text, encoding="utf-8")
        try:
            load_installed_apps(folder=folder, errors=errors)
            # This imports the package that an App file names in ``python``.
            discover_apps(errors)
            # A model with a wrong relationship breaks the models of every app. SQLAlchemy
            # finds it here, and not in the first query of a run.
            configure_mappers()
        except ManifestError as error:
            refusals = str(error).replace(f"{folder}/", "").splitlines()
            raise FilesRefusedError(refusals) from error
        except Exception as error:
            logger.exception("The app server cannot load the files.")
            raise FilesRefusedError([describe_error(error)]) from error
    return get_manifest(errors)


def describe_error(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def get_manifest(errors: dict[str, Exception]) -> dict:
    """What the app server serves: each app with its workflows, and the workflows of the Workflow
    files, which belong to no app. ``errors`` holds the error of each app that failed. An
    app that ships with Druks runs in web, so it is here only when it failed."""
    apps = {}
    for app in registry.iter_apps():
        if app.name in errors or app.package.startswith("druks."):
            continue
        with collect_error(app.name, errors):
            check_app(app)
            apps[app.name] = {
                "name": app.name,
                "package": app.package,
                # The package of an App file is only a name. Its code is in ``python``.
                "python": app.manifest.python if app.manifest else app.package,
                "icon": app.icon,
                "description": app.description,
                "has_app_file": app.has_app_file,
                "version": get_version(app),
                "status": "loaded",
                "workflows": [describe_workflow(workflow) for workflow in app.workflows.all()],
                "instructions": describe_instructions(app.instructions),
                "services": describe_services(app),
                "routes": requests.describe_routes(app),
                "openapi": requests.describe_openapi(app),
                "settings": describe_settings(app.settings_model or AppSettings),
                "webhooks": requests.describe_webhooks(app),
                "subscriptions": requests.describe_subscriptions(app),
                "sign_in_events": sorted(list_sign_in_events(app)),
                "subject_types": app.subject_types(),
                "navigation": [page.name for page in app.navigation_pages()],
                "pages": describe_pages(app),
                "operations": [operation.model_dump() for operation in app.operations().values()],
                # What core sends with a page of an App file depends on them.
                "form_types": sorted(list_form_types(app.manifest)) if app.manifest else [],
            }
    for name, error in errors.items():
        logger.error("The app %s does not load in the app server.", name, exc_info=error)
        apps[name] = {
            "name": name,
            "version": None,
            "status": "failed",
            "error": describe_error(error),
            "workflows": [],
        }
    return {
        "apps": [apps[name] for name in sorted(apps)],
        "workflows": [
            describe_workflow(workflow)
            | {
                "services": describe_services(workflow),
                "subscriptions": requests.describe_subscriptions(workflow),
                "sign_in_events": sorted(list_sign_in_events(workflow)),
            }
            for workflow in registry.workflow_registry.all()
            # The workflow of a Watcher file has no manifest.
            if workflow.manifest
        ],
        # The starts of the Workflow files.
        "routes": requests.describe_routes(None),
        "openapi": requests.describe_openapi(None),
        # Those of the Workflow files and of the Step files.
        "instructions": describe_instructions(registry.instruction_registry),
    }


def get_version(app: type[App]) -> str | None:
    """The version that an App file gives, or else that of the installed package."""
    if app.has_app_file:
        return app.manifest.version
    [entry] = entry_points(group="druks.apps", name=app.name)
    return entry.dist.version


def describe_pages(app: type[App]) -> list[dict]:
    """The pages of ``app``, in route-match order."""
    return [
        {
            "name": page.name,
            "label": page.label,
            "path": page.path,
            "parent": page.parent.name if page.parent else None,
            "subject_type": page.subject.subject_type if page.subject else None,
            "order": page.order,
        }
        for page in app.pages()
    ]


def describe_workflow(workflow: type[Workflow]) -> dict:
    input_model = workflow._run_input_model
    sandbox = None
    if workflow.sandbox is not Workflow.sandbox:
        sandbox = {
            "setup": workflow.sandbox.setup,
            # Core adds the agent toolchain of its own version.
            "script": workflow.sandbox.read_own_script().decode(),
            "provider": workflow.sandbox.provider,
            "env": workflow.sandbox.env,
        }
    return {
        "kind": workflow.kind,
        # Core has the class of a sign-in.
        "is_on_sign_in": workflow.subject is Connection,
        # The class of the row is only in the app server, and core decides who sees a run on it.
        "row": {
            "type": workflow.subject.subject_type,
            "label": workflow.get_subject_label(),
            "has_owner": workflow._has_owned_rows(),
        }
        if workflow.subject and workflow.subject is not Connection
        else None,
        "input_schema": input_model.model_json_schema() if input_model else None,
        "settings": describe_settings(workflow.Settings),
        "every": workflow.every,
        # Whether a tick starts a run for each row. Without it, the tick is the run.
        "ticks_on_rows": hasattr(workflow, "schedule.tick"),
        # Whether a time field of a row starts it.
        "has_timers": hasattr(workflow, "schedule.time"),
        "fingerprint": workflow._fingerprint,
        "runs_wait_in_line": workflow._runs_wait_in_line,
        "steps_reuse_sandbox": workflow.steps_reuse_sandbox,
        "sandbox": sandbox,
        # For a workflow of a file: the inputs that core checks at a start, and whether a
        # step acts as a user, for whom the run can wait.
        "checked_inputs": get_checked_inputs(workflow) if workflow.manifest else {},
        "acts_as_user": bool(workflow.manifest and list_user_sign_ins(workflow.manifest)),
        "text_answers": workflow.text_answers,
        "file": {
            "label": workflow.get_label(),
            "description": workflow.manifest.description,
            "agent": workflow.manifest.agent,
            # As the file gives them, so that core reads them with the same check.
            "steps": [
                step.model_dump(mode="json", by_alias=True, exclude_unset=True)
                for step in workflow.manifest.steps
            ],
            # A person can start it from a chat with its kind.
            "start_operation": get_start_operation(workflow.manifest)
            if workflow.manifest.runs.on_demand
            else None,
            # Only a Workflow file has a schedule that shows its answer.
            "text_outputs": [] if workflow.app else list_text_outputs(workflow.manifest),
        }
        if workflow.manifest
        else None,
    }


def describe_settings(model: type[BaseModel]) -> list[dict]:
    """The fields of the settings ``model``. Core puts the saved value in each one."""
    return [
        SettingsFieldResponse.from_field(
            name, field, value=field.default, overridden=False, managed=False
        ).model_dump(mode="json")
        for name, field in model.model_fields.items()
    ]


def describe_instructions(instructions: registry.Registry) -> list[dict]:
    """What Settings shows of each instruction, and what core gives to its agent."""
    return [
        {
            "id": instruction.id,
            "name": instruction.name,
            "description": instruction.description,
            "timeout": instruction.timeout,
            "include_plugins": instruction.include_plugins,
            "include_mcp": instruction.include_mcp,
            "skills": instruction.skills,
            "secrets": [secret.id for secret in instruction.secrets],
            "browser": {
                name: getattr(instruction.browser, name) for name in ("headless", "read_only")
            }
            if instruction.has_own_browser
            else None,
        }
        for instruction in instructions.all()
    ]


def describe_services(owner: type[App] | type[Workflow]) -> list[dict]:
    """The services that ``owner`` uses, with the scopes that it asks for at each one."""
    return [
        {
            "name": declared.name,
            "service": declared.service.slug,
            "scopes": declared.scopes,
            "is_allowed_by_person": declared.is_allowed_by_person,
            "is_shared": declared.is_shared,
        }
        for declared in vars(owner).values()
        if type(declared) is ScopedService
    ]


def check_app(app: type[App]) -> None:
    """Raise ``AppRefusedError`` for a part of ``app`` that the app server cannot run."""
    # A task registers with DBOS when Python defines it, also in a process with no DBOS.
    for name in _get_or_create_dbos_registry().workflow_info_map:
        owner, _, task = name.partition(".")
        if owner == app.name:
            raise AppRefusedError(
                f"The app {app.name} has the @task {task}, and the app server runs no task. "
                "Make it a Workflow."
            )
    check_settings(app.settings_model or AppSettings, f"the app {app.name}")
    for workflow in app.workflows.all():
        # Druks writes the steps of a workflow of a file.
        if not workflow.manifest:
            if workflow.every and workflow.dispatch:
                raise AppRefusedError(
                    f"The workflow {workflow.kind} has every and dispatch(), and a schedule "
                    "runs no dispatch() of the app server. Make it a workflow of an App file with "
                    "a record and onSchedule."
                )
            check_settings(workflow.Settings, f"the workflow {workflow.kind}")
            check_return_types(workflow)


def check_settings(model: type[BaseModel], owner: str) -> None:
    """Raise ``AppRefusedError`` for a secret in the settings ``model`` of ``owner``."""
    for name, field in model.model_fields.items():
        if field_kind(field) == "secret":
            raise AppRefusedError(
                f"The setting {name} of {owner} is a secret, and the app server gets no secret. "
                "Remove it from Settings. A Service file can hold the key of a service."
            )


def check_return_types(workflow: type[Workflow]) -> None:
    """Raise ``AppRefusedError`` for a step of ``workflow`` whose return type cannot make a
    saved result a Python value again."""
    for name, member in vars(workflow).items():
        method = getattr(member, "__wrapped__", None)
        if not getattr(method, "_durable_step", False):
            continue
        label = f"{workflow.__module__}.{workflow.__name__}.{name}()"
        try:
            return_type = get_type_hints(method)["return"]
        except KeyError:
            raise AppRefusedError(
                f"{label} declares no return type. The app server reads the saved result of a "
                "step with it. Declare it, or declare None."
            ) from None
        except Exception as error:
            raise AppRefusedError(
                f"Python cannot read the types of {label}: {error}. Import each type that "
                "the method names."
            ) from error
        try:
            TypeAdapter(return_type)
        except Exception as error:
            raise AppRefusedError(
                f"{label} returns {return_type}, which Pydantic cannot read. Return plain "
                "values or a Pydantic model."
            ) from error
