from functools import cached_property
from pathlib import Path

from druks import registry

# The check refuses a record that makes a table of Druks, and the table of this package
# is one of them only when its model is loaded.
from druks.manifests import files, models, spec  # noqa: F401
from druks.manifests.exceptions import ManifestError, Refusal
from druks.models import Base
from druks.secrets.enums import SecretKind
from druks.webhooks import WebhookEvent

from .base import FileCheck, find_circle


class Installation:
    def __init__(self, manifests: files.ManifestSet, lint: bool) -> None:
        self.manifests = manifests
        self.lint = lint
        self.steps = manifests.steps
        self.workflows = manifests.workflows
        self.watchers = manifests.watchers_by_event
        services = registry.service_registry.declared()
        # The loader puts the class of a Service file in the module
        # druks_manifest_<name>. The file gives its secret fields below, so a check
        # after the load does not count it as a service of Python.
        self.python_services = {
            service.slug: {name for name, field in vars(service.fields).items() if field.is_secret}
            # The app that a service installed has a token, which is no field of the card.
            | ({"access_token"} if service.Authentication.oauth else set())
            for service in services
            if not service.__module__.startswith("druks_manifest_")
        }
        self.secret_fields = {
            name: {secret.name for secret in service.secrets}
            for name, service in manifests.services.items()
        } | self.python_services
        self.client_factories = {
            service.slug: service.get_client
            for service in services
            if hasattr(service, "get_client")
        }
        # A box sends a secret to one host, and it holds no key that issues tokens.
        self.services_no_box_holds = {
            service.slug
            for service in services
            if not (service.host and service.secret_kind == SecretKind.STATIC)
        }
        self.key_or_sign_in_services = {
            service.slug for service in services if service.Authentication.has_key_or_sign_in()
        }
        self.granted_account_services = registry.service_registry.list_granted_account_services()
        sign_in_services = registry.service_registry.list_sign_in_services()
        # A field typed with one of these services holds one sign-in. A box sends a sign-in
        # only to the host of its service, so each one maps to that host.
        self.sign_in_services = {slug: service.host for slug, service in sign_in_services.items()}
        self.access_names = {
            slug: set(service.Authentication.get_client().access)
            for slug, service in sign_in_services.items()
        }
        # The registry also holds the event of each loaded Watcher file, which is no
        # ``WebhookEvent``. The check counts such an event only from the file, as the next
        # start does.
        webhook_fields = {
            name: set(model.model_fields)
            for name, model in registry.event_registry.items()
            if issubclass(model, WebhookEvent)
        }
        self.webhook_events = set(webhook_fields)
        self.events = webhook_fields | {
            manifest.emits.name: set(manifest.emits.field_names)
            for manifest in manifests.values()
            if manifest.kind == "Watcher"
        }
        # The tables of Druks and of the Python apps. The loader keeps the classes of an
        # App file in the module ``<package>.manifest``, and a check after a load does
        # not count their tables.
        self.python_tables = set(Base.metadata.tables) - {
            mapper.local_table.name
            for mapper in Base.registry.mappers
            if mapper.class_.__module__.endswith(".manifest")
        }
        # The apps of Python. The loader files the app of an App file in the same
        # registry, and a check after a load does not count it.
        self.python_apps = {app.name for app in registry.app_registry.all() if not app.has_app_file}

    @cached_property
    def sign_in_events(self) -> dict[str, spec.Watcher]:
        # A watcher of a service whose card takes a key or a sign-in client can also poll
        # the card, so its event is not here. ``get_sign_in_events`` says when it counts.
        return {
            name: watcher
            for name, watcher in self.watchers.items()
            if watcher.watches in self.sign_in_services
            and watcher.watches not in self.key_or_sign_in_services
        }

    @cached_property
    def holders(self) -> dict[str, Path]:
        holders = {}
        for path, manifest in self.manifests.items():
            holders.setdefault(manifest.name, path)
        return holders

    @cached_property
    def app_names(self) -> list[str]:
        return sorted(
            manifest.name for manifest in self.manifests.values() if manifest.kind == "App"
        )

    @cached_property
    def package_holders(self) -> dict[str, Path]:
        holders = {}
        for path, manifest in self.manifests.items():
            if manifest.kind == "App" and manifest.python:
                holders.setdefault(manifest.python, path)
        return holders

    @cached_property
    def item_inputs(self) -> dict[str, set[str]]:
        """By the name of each Workflow file, the inputs that a ``forEach`` gives."""
        inputs = {name: set() for name in self.workflows}
        for workflow in self.manifests.list_workflows().values():
            for step in workflow.steps:
                if step.uses in self.workflows:
                    inputs[step.uses].update(step.for_each)
        return inputs

    @cached_property
    def file_checks(self) -> list[FileCheck]:
        checks = []
        for path, manifest in self.manifests.items():
            if manifest.kind not in FileCheck.by_key:
                raise ManifestError(
                    f"{path}: The check has no rules for the kind '{manifest.kind}'."
                )
            checks.append(FileCheck.by_key[manifest.kind](self, path, manifest))
        return checks

    @cached_property
    def start_circle(self) -> list[str]:
        """The circle that ``find_circle`` gives, by the kind of each workflow. Only the check
        of the first kind refuses it, so one circle has one refusal."""
        starters = {
            name: set(workflow.runs.on_workflow_finished)
            for name, workflow in self.workflows.items()
        }
        for check in self.file_checks:
            starters |= check.list_starters()
        for kind, workflow in self.manifests.list_workflows().items():
            for step in workflow.steps:
                if step.uses in self.workflows:
                    starters[step.uses].add(kind)
        return find_circle(starters)

    def get_sign_in_events(self, workflow: spec.WorkflowPart) -> dict[str, spec.Watcher]:
        if workflow.record:
            return self.sign_in_events
        services = self.key_or_sign_in_services.intersection(
            entry.type for entry in workflow.inputs
        )
        return self.sign_in_events | {
            name: watcher for name, watcher in self.watchers.items() if watcher.watches in services
        }

    def is_on_sign_in(self, workflow: spec.WorkflowPart) -> bool:
        """Whether an event of ``workflow`` gives its runs the sign-in of a person."""
        return bool(self.get_sign_in_events(workflow).keys() & workflow.runs.on_event)

    def list_refusals(self) -> list[Refusal]:
        return [refusal for check in self.file_checks for refusal in check.list_refusals()]
