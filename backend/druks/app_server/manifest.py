"""What the manifest of the app server says of each app and each workflow. Web declares them from
it."""

from importlib.metadata import entry_points

from pydantic import BaseModel

from druks import registry
from druks.apps import App, AppSettings
from druks.manifests.actions import get_checked_inputs, get_start_operation
from druks.manifests.pages import list_form_types
from druks.manifests.spec import list_user_sign_ins
from druks.manifests.workflow_pages import list_text_outputs
from druks.services.base import Connection, ScopedService
from druks.user_settings.schemas import SettingsFieldResponse
from druks.workflows import Workflow

from . import api, deliveries, subscribers


def describe_app(app: type[App]) -> dict:
    """What web needs to declare ``app``, an app that loaded."""
    return {
        "name": app.name,
        "package": app.package,
        # The package of an App file is only a name. Its code is in ``python``.
        "python": app.manifest.python if app.manifest else app.package,
        "icon": app.icon,
        "description": app.description,
        "has_app_file": app.has_app_file,
        "version": get_app_version(app),
        "status": "loaded",
        "workflows": [describe_workflow(workflow) for workflow in app.workflows.all()],
        "instructions": describe_instructions(app.instructions),
        "services": describe_services(app),
        "routes": api.describe_routes(app),
        "openapi": api.describe_openapi(app),
        "settings": describe_settings(app.settings_model or AppSettings),
        "webhooks": deliveries.describe_webhooks(app),
        "subscriptions": subscribers.describe_subscriptions(app),
        "sign_in_events": sorted(app.list_sign_in_events()),
        "subject_types": app.subject_types(),
        "navigation": [page.name for page in app.navigation_pages()],
        "pages": describe_pages(app),
        "operations": [operation.model_dump() for operation in app.operations().values()],
        # What core sends with a page of an App file depends on them.
        "form_types": sorted(list_form_types(app.manifest)) if app.manifest else [],
    }


def get_app_version(app: type[App]) -> str | None:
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


def describe_settings(settings_model: type[BaseModel]) -> list[dict]:
    """The fields of ``settings_model``. Core puts the saved value in each one."""
    return [
        SettingsFieldResponse.from_field(
            name, field, value=field.default, overridden=False, managed=False
        ).model_dump(mode="json")
        for name, field in settings_model.model_fields.items()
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
