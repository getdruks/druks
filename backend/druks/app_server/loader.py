"""Load the apps and the manifest files of a release in the app server."""

import logging
import tempfile
from pathlib import Path
from typing import get_type_hints

from dbos._dbos import _get_or_create_dbos_registry
from pydantic import BaseModel, TypeAdapter
from sqlalchemy.orm import configure_mappers

from druks import registry
from druks.apps import App, AppSettings
from druks.apps.loader import collect_error, discover_apps, load_installed_apps
from druks.apps.settings import field_kind
from druks.manifests.exceptions import ManifestError
from druks.settings import configure_settings, get_settings
from druks.workflows import Workflow

from . import api, manifest, subscribers
from .exceptions import AppRefusedError, FilesRefusedError

logger = logging.getLogger(__name__)


def load_files(file_texts: dict[str, str], disabled_apps: list[str]) -> dict:
    """Load every app of the installation but ``disabled_apps`` together with ``file_texts``, the
    text of each manifest file by its name, and return the manifest of the app server. An app that
    fails is in the manifest with its error. ``FilesRefusedError`` when the files do not load.
    Python cannot unload a class, so a process calls this once."""
    # The app server has no druks.toml.
    tables = {name: {"enabled": False} for name in disabled_apps}
    configure_settings(get_settings().model_copy(update={"apps": tables}))
    errors_by_app: dict[str, Exception] = {}
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        for file_name, text in file_texts.items():
            (folder / file_name).write_text(text, encoding="utf-8")
        try:
            load_installed_apps(folder=folder, errors=errors_by_app)
            # This imports the package that an App file names in ``python``.
            discover_apps(errors_by_app)
            # A model with a wrong relationship breaks the models of every app. SQLAlchemy
            # finds it here, and not in the first query of a run.
            configure_mappers()
        except ManifestError as error:
            refusals = str(error).replace(f"{folder}/", "").splitlines()
            raise FilesRefusedError(refusals) from error
        except Exception as error:
            logger.exception("The app server cannot load the files.")
            raise FilesRefusedError([describe_error(error)]) from error
    return make_manifest(errors_by_app)


def describe_error(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def make_manifest(errors_by_app: dict[str, Exception]) -> dict:
    """What the app server serves: each app with its workflows, and the workflows of the Workflow
    files, which belong to no app. ``errors_by_app`` holds the error of each app that failed. An
    app that ships with Druks runs in web, so it is here only when it failed."""
    apps = {}
    for app in registry.iter_apps():
        if app.name in errors_by_app or app.package.startswith("druks."):
            continue
        with collect_error(app.name, errors_by_app):
            check_app_is_supported(app)
            apps[app.name] = manifest.describe_app(app)
    for name, error in errors_by_app.items():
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
            manifest.describe_workflow(workflow)
            | {
                "services": manifest.describe_services(workflow),
                "subscriptions": subscribers.describe_subscriptions(workflow),
                "sign_in_events": sorted(workflow.list_sign_in_events()),
            }
            for workflow in registry.workflow_registry.all()
            # The workflow of a Watcher file has no manifest.
            if workflow.manifest
        ],
        # The starts of the Workflow files.
        "routes": api.describe_routes(None),
        "openapi": api.describe_openapi(None),
        # Those of the Workflow files and of the Step files.
        "instructions": manifest.describe_instructions(registry.instruction_registry),
    }


def check_app_is_supported(app: type[App]) -> None:
    """Raise ``AppRefusedError`` for a part of ``app`` that the app server cannot run."""
    # A task registers with DBOS when Python defines it, also in a process with no DBOS.
    for name in _get_or_create_dbos_registry().workflow_info_map:
        owner, _, task = name.partition(".")
        if owner == app.name:
            raise AppRefusedError(
                f"The app {app.name} has the @task {task}, and the app server runs no task. "
                "Make it a Workflow."
            )
    check_settings_have_no_secret(app.settings_model or AppSettings, f"the app {app.name}")
    for workflow in app.workflows.all():
        # Druks writes the steps of a workflow of a file.
        if not workflow.manifest:
            if workflow.every and workflow.dispatch:
                raise AppRefusedError(
                    f"The workflow {workflow.kind} has every and dispatch(), and a schedule "
                    "runs no dispatch() of the app server. Make it a workflow of an App file with "
                    "a record and onSchedule."
                )
            check_settings_have_no_secret(workflow.Settings, f"the workflow {workflow.kind}")
            check_return_types(workflow)


def check_settings_have_no_secret(settings_model: type[BaseModel], owner_label: str) -> None:
    """Raise ``AppRefusedError`` for a secret in ``settings_model``, the settings of
    ``owner_label``."""
    for name, field in settings_model.model_fields.items():
        if field_kind(field) == "secret":
            raise AppRefusedError(
                f"The setting {name} of {owner_label} is a secret, and the app server gets "
                "no secret. Remove it from Settings. A Service file can hold the key of a service."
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
