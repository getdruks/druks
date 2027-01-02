"""The manifest files of one installation together."""

from functools import cached_property

from druks import registry

# The check refuses a record that makes a table of Druks, and the table of this package
# is one of them only when its model is loaded.
from druks.manifests import models, spec  # noqa: F401
from druks.manifests.exceptions import ManifestError, Refusal
from druks.models import Base
from druks.secrets.enums import SecretKind
from druks.webhooks import WebhookEvent

from .app import AppCheck
from .base import FileCheck, find_circle
from .service import ServiceCheck
from .step_file import StepFileCheck
from .watcher import WatcherCheck
from .workflow import WorkflowFileCheck


class Installation:
    """The manifests that one Druks holds together, and what a name in them can point
    to: a Step file, a Workflow file, a service with its secret fields and its client, and
    an event with its fields."""

    def __init__(self, manifests: spec.ManifestSet, lint: bool) -> None:
        self.manifests = manifests
        self.lint = lint
        self.steps = self.manifests.steps
        self.workflows = self.manifests.workflows
        # The loader puts the class of a Service file in the module
        # druks_manifest_<name>. The file gives its secret fields below, so a check
        # after the load does not count it as a service of Python.
        self.python_services = {
            service.slug: {name for name, field in vars(service.fields).items() if field.is_secret}
            # The app that a service installed has a token, which is no field of the card.
            | ({"access_token"} if service.Authentication.oauth else set())
            for service in registry.service_registry.declared()
            if not service.__module__.startswith("druks_manifest_")
        }
        self.client_factories = {
            service.slug: service.get_client
            for service in registry.service_registry.declared()
            if hasattr(service, "get_client")
        }
        # A box sends a secret to one host, and it holds no key that issues tokens.
        self.services_no_box_holds = {
            service.slug
            for service in registry.service_registry.declared()
            if not (service.host and service.secret_kind == SecretKind.STATIC)
        }
        sign_in_services = registry.service_registry.list_sign_in_services()
        # A field typed with one of these services holds one sign-in. A box sends a sign-in
        # only to the host of its service, so each one maps to that host.
        self.sign_in_services = {slug: service.host for slug, service in sign_in_services.items()}
        self.granted_account_services = registry.service_registry.list_granted_account_services()
        self.key_or_sign_in_services = {
            service.slug
            for service in registry.service_registry.declared()
            if service.Authentication.has_key_or_sign_in()
        }
        # The names that each service gives to what the token of a sign-in can do.
        self.access_names = {
            slug: set(service.Authentication.get_client().access)
            for slug, service in sign_in_services.items()
        }
        self.service_files = self.manifests.services
        self.secret_fields = {
            name: {secret.name for secret in service.secrets}
            for name, service in self.service_files.items()
        } | self.python_services
        # A loaded Watcher file has its event in the registry too. The check counts that
        # event only from the file, as the next start does.
        self.events = {
            name: set(model.model_fields)
            for name, model in registry.event_registry.items()
            if issubclass(model, WebhookEvent)
        } | {
            manifest.emits.name: set(manifest.emits.field_names)
            for manifest in manifests.values()
            if manifest.kind == "Watcher"
        }
        # The events that a webhook publishes. A loaded Watcher file has its event in the
        # registry too, so a check after a load must not count that event here.
        self.webhook_events = {
            name
            for name, model in registry.event_registry.items()
            if issubclass(model, WebhookEvent)
        }
        self.watchers = self.manifests.watchers_by_event
        # The event of each watcher on a sign-in: an event of the person who signed in. The
        # watcher of a service whose card takes a key or a sign-in client can also poll the
        # card, so ``get_sign_in_events`` says when its event is one of these.
        self.sign_in_events = {
            name: watcher
            for name, watcher in self.watchers.items()
            if watcher.watches in self.sign_in_services
            and watcher.watches not in self.key_or_sign_in_services
        }
        # The first file of each name.
        self.holders = {}
        for path, manifest in manifests.items():
            self.holders.setdefault(manifest.name, path)
        self.app_names = sorted(
            manifest.name for manifest in manifests.values() if manifest.kind == "App"
        )
        # The first App file of each package.
        self.package_holders = {}
        for path, manifest in manifests.items():
            if manifest.kind == "App" and manifest.python:
                self.package_holders.setdefault(manifest.python, path)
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
        # The inputs of each Workflow file that a ``forEach`` gives, by the name of the file.
        self.item_inputs = {name: set() for name in self.workflows}
        for workflow in manifests.list_workflows().values():
            for step in workflow.steps:
                if step.uses in self.workflows:
                    self.item_inputs[step.uses].update(step.for_each)

    @cached_property
    def file_checks(self) -> list[FileCheck]:
        checks = []
        for path, manifest in self.manifests.items():
            if manifest.kind not in FILE_CHECKS:
                raise ManifestError(
                    f"{path}: The check has no rules for the kind '{manifest.kind}'."
                )
            checks.append(FILE_CHECKS[manifest.kind](self, path, manifest))
        return checks

    @cached_property
    def start_circle(self) -> list[str]:
        """The kinds of the workflows that start each other with no end, as ``find_circle``
        gives them. The first one takes the refusal."""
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
        """The events that can give a sign-in to a workflow with these inputs and record."""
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
        """A refusal for each name that is taken, or that points to nothing."""
        return [refusal for check in self.file_checks for refusal in check.list_refusals()]


# The check of a file by its ``kind``. An Agent file names nothing that another file holds.
FILE_CHECKS: dict[str, type[FileCheck]] = {
    "App": AppCheck,
    "Workflow": WorkflowFileCheck,
    "Step": StepFileCheck,
    "Service": ServiceCheck,
    "Watcher": WatcherCheck,
}
