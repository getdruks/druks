import ast
import graphlib
import importlib.util
import inspect
import json
import os
import pkgutil
import re
import subprocess
from collections.abc import Iterator
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from types import NoneType

import jinja2
import pydantic
import yaml
from croniter import CroniterBadDateError, croniter
from jinja2 import meta, nodes

from druks import registry, services
from druks.apps.base import RESERVED_NAMES, RESERVED_SEGMENTS
from druks.files import File
from druks.models import Base, snake_name
from druks.prompts.filters import add_regex_filters, compile_pattern
from druks.secrets.enums import SecretKind
from druks.services.github import Github
from druks.settings import list_disabled_services
from druks.ui.constants import ABSOLUTE_URL
from druks.webhooks import WebhookEvent

# The check refuses a record that makes a table of Druks, and the table of this package
# is one of them only when its model is loaded.
from . import constants, models, spec  # noqa: F401
from .exceptions import ManifestError
from .python_types import IS_UNCHANGED, value_type


def read_file(path: Path) -> str:
    """The text of the file at ``path``, with its own line ends."""
    try:
        return path.read_bytes().decode()
    except OSError as error:
        raise ManifestError(error.strerror) from error
    except UnicodeDecodeError as error:
        raise ManifestError("The file is not UTF-8 text. Save it as UTF-8.") from error


def parse_file(path: Path, text: str) -> spec.Manifest:
    """What the manifest file at ``path`` declares in ``text``. Raise ``ManifestError`` with
    one line for each problem of the file by itself."""
    text = text.replace("\r\n", "\n")
    is_agent = path.suffix == ".md"
    try:
        if is_agent:
            return parse_agent(text)
        return spec.MANIFEST.validate_python(yaml.load(text, Loader=UniqueKeyLoader))
    except pydantic.ValidationError as error:
        refusals = list_shape_refusals(error, starts_with_kind=not is_agent)
        raise ManifestError("\n".join(refusals)) from error
    except RecursionError as error:
        raise ManifestError(
            "The file holds too many values inside each other. Write it with fewer levels."
        ) from error
    except yaml.MarkedYAMLError as error:
        raise ManifestError(f"line {error.problem_mark.line + 1}: {error.problem}") from error
    # YAML raises a plain ValueError for a date that does not exist, such as 2026-13-01.
    except (yaml.YAMLError, ValueError) as error:
        reason = " ".join(str(error).split())
        raise ManifestError(reason.replace(' in "<unicode string>",', " at")) from error


def parse_agent(text: str) -> spec.Agent:
    """The agent that the text of an Agent file declares. The keys are above the second
    line of three hyphens, and the instructions are all the text below it."""
    frontmatter, end, instructions = (text + "\n").partition("\n---\n")
    if not (text.startswith("---\n") and end):
        raise ManifestError(
            "Start and end the keys of the Agent file with a line of three hyphens."
        )
    fields = yaml.load(frontmatter, Loader=UniqueKeyLoader)
    match fields:
        case {"instructions": _}:
            raise ManifestError("Write the instructions below the second line of three hyphens.")
        case dict():
            fields["instructions"] = instructions.removeprefix("\n").rstrip("\n")
    return spec.Agent.model_validate(fields)


def list_agents_of_two_files(manifests: dict[str, spec.Agent]) -> dict[str, str]:
    """The refusal of each Agent file whose agent another file names too, by file."""
    files_by_slug: dict[str, list[str]] = {}
    for file, manifest in manifests.items():
        files_by_slug.setdefault(manifest.name, []).append(file)
    return {
        file: (
            f"More than one file names the agent '{slug}': {', '.join(files)}. Keep only one file."
        )
        for slug, files in files_by_slug.items()
        if len(files) > 1
        for file in files
    }


class UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys of one mapping and says nothing, so the
    author loses the first one. This loader refuses the second key."""

    def construct_mapping(self, node, deep=False):
        keys = []
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in keys:
                raise yaml.constructor.ConstructorError(
                    problem=f"The key '{key}' is here twice. Keep one of them.",
                    problem_mark=key_node.start_mark,
                )
            keys.append(key)
        return super().construct_mapping(node, deep)


def is_cron(text: str) -> bool:
    # DBOS reads a sixth field as seconds at the start, croniter as seconds at the end.
    return len(text.split()) == 5 and croniter.is_valid(text)


def comes_due(cron: str) -> bool:
    """Whether ``cron`` names a date that exists. '0 9 30 2 *' is a cron, and no February
    has a day 30."""
    try:
        croniter(cron).get_next(datetime)
    except CroniterBadDateError:
        return False
    return True


def list_sign_ins(record: spec.Record | None, records: dict[str, spec.Record]) -> dict:
    """The service of the sign-in that a row of ``record`` holds, by the name of its key.
    It is empty when a row holds no sign-in, and for a workflow with no record."""
    if record and spec.holds_a_sign_in(record, records):
        key = record.key_field
        return {key.name: key.type}
    return {}


def find_circle(graph: dict) -> list[str]:
    """One circle of ``graph``, which holds for each name the names that come before it.
    Each name of the circle comes before the next one, and the last is the first. It is
    empty when the graph has no circle."""
    try:
        graphlib.TopologicalSorter(graph).prepare()
    except graphlib.CycleError as error:
        return error.args[1]
    return []


def has_field(record: spec.Record, path: list[str], records: dict[str, spec.Record]) -> bool:
    """Whether ``path`` names a field of ``record``, through fields typed with a record."""
    for name in path:
        # The path left the records. The check does not know what a plain value holds.
        if not record:
            return True
        fields = record.fields_by_name
        if name not in fields:
            return False
        record = records.get(fields[name].type)
    return True


def is_given(name, record, records, values) -> bool:
    """Whether a name of ``needs`` or ``ask`` is a value of the run or a field of its record."""
    path = name.split(".")
    return path[0] in values or bool(record and has_field(record, path, records))


def check_stored_field(record, records, name, key, *, is_write: bool = False):
    """Yield a refusal when ``name``, a field of ``record`` or a path through its links
    and its lists, names a counted field. A workflow and an event read and write only
    what a table holds. A step cannot write the guest field."""
    for part in name.split("."):
        field = spec.find_field(record, records, [part])
        if not field:
            break
        if field.is_counted:
            yield key, f"Druks counts '{name}' only on a page. Name a field that a table holds."
        if is_write and field.type == "guest":
            yield key, f"A step cannot write the guest field '{name}'. Remove it from the output."
        record = records.get(field.type)


def check_read(name, key, record, records, values):
    """Yield a refusal when a step cannot read ``name`` in its ``needs`` or its ``ask``."""
    yield from check_stored_field(record, records, name, key)
    if not is_given(name, record, records, values):
        yield (
            key,
            f"'{name}' names a value that no input, field or earlier output gives. Name an "
            "input, a field of the record, or an output of an earlier step.",
        )
    # A step reads its record one link deep, so a longer name is always empty.
    elif name.count(".") > 1:
        yield (
            key,
            f"'{name}' reads through more than one link. A step reads a field of its "
            "record or a field of a linked row, such as product.profile. Name a value "
            "that one link reaches.",
        )


def get_field_reads(template: nodes.Template, root: str) -> set[str]:
    """The fields that the template reads from ``root`` by name."""
    fields = set()
    for read in template.find_all((nodes.Getattr, nodes.Getitem)):
        name, path = spec.split_read(read)

        if name == root and len(path) == 1:
            fields.add(path[0])
    return fields


def parse_template(text, key):
    """The template and the names it reads that Jinja does not give. Yield a refusal
    if Jinja cannot read the template or Python cannot compile a literal pattern, and
    one for each line that reads another template."""
    environment = jinja2.Environment()
    add_regex_filters(environment)
    try:
        template = environment.parse(text)
        # Jinja finds a filter or a test that does not exist only here.
        undeclared = meta.find_undeclared_variables(template) - set(environment.globals)
    except jinja2.TemplateSyntaxError as error:
        reason = error.message.rstrip(".")
        yield key, f"Line {error.lineno} is not a template: {reason}. Correct it."
        return

    for call in template.find_all(nodes.Filter):
        match call:
            case nodes.Filter(name="regex_search", args=[nodes.Const(value=str() as pattern)]):
                try:
                    compile_pattern(pattern)
                except jinja2.TemplateRuntimeError as error:
                    yield key, f"Line {call.lineno}: {error}. Correct the pattern."
    for other in template.find_all((nodes.Include, nodes.Import, nodes.FromImport, nodes.Extends)):
        yield key, f"Line {other.lineno} reads another template. Remove the line."
    return template, undeclared


def check_plain_field_template(text: str, key: str, root: str, fields: dict[str, spec.Field]):
    """Yield a refusal for each read of the template ``text`` at ``key`` that is no
    field of ``fields`` with one plain value, read by name as ``root.<name>``. The line
    under a number of ``metrics`` and the ``url`` of a record read only such fields."""
    parsed = yield from parse_template(text, key)

    if parsed:
        template, roots = parsed
        for name in sorted(roots - {root}):
            yield key, f"'{name}' names nothing here. Read a field as {root}.<name>."
        field_roots = {
            id(read.node)
            for read in template.find_all((nodes.Getattr, nodes.Getitem))
            if spec.split_read(read)[0] == root
        }
        for read in template.find_all(nodes.Name):
            if read.name == root and read.ctx == "load" and id(read) not in field_roots:
                yield key, f"Read each field by name as {root}.<name>."
        for name in sorted(get_field_reads(template, root)):
            if name not in fields:
                yield key, f"The {root} has no field '{name}'. Read a field as {root}.<name>."
            elif not fields[name].holds_one_plain_value:
                yield (
                    key,
                    f"This text cannot read '{root}.{name}'. Read a field that holds one "
                    "text, number, true or false, or time.",
                )


def check_event_template(text, key, name, event_fields):
    """Yield a refusal for each name or field that a template of ``onEvent`` cannot read."""
    parsed = yield from parse_template(text, key)

    if parsed:
        template, undeclared = parsed
        for root in sorted(undeclared - constants.EVENT_ROOTS):
            yield (
                key,
                f"'{root}' names nothing. Read only event, now, duration and time. "
                f"Name a field of '{name}' as event.<name>.",
            )
        for field in sorted(get_field_reads(template, "event") - event_fields):
            yield (
                key,
                f"The event '{name}' has no field '{field}'. Its fields are: "
                f"{', '.join(sorted(event_fields)) or 'none'}.",
            )


def check_template(text, key, records, uses, *, listed: spec.Record | None = None):
    """Yield a refusal for each name that the template reads and nothing gives: a name
    other than ``record``, ``workflow``, ``workspace``, ``now``, ``duration`` and ``time``, and a
    ``workflow.<name>`` or ``record.<name>`` that no step gives. For ``where``, ``listed``
    is the record that the field in ``remove`` lists. Only ``where`` reads its fields
    as ``row.<name>``. ``uses`` holds the record and the values of each step that fills
    the template. A step that lacks a value reads it as empty. Return the parsed
    template so a file argument can check what it reads."""
    parsed = yield from parse_template(text, key)

    if parsed:
        template, undeclared = parsed
        if listed:
            undeclared.discard("row")
            fields = {field.name for field in listed.fields}

            for name in sorted(get_field_reads(template, "row")):
                yield from check_stored_field(listed, records, name, key)
                if name not in fields:
                    yield (
                        key,
                        f"The record '{listed.name}' has no field '{name}'. "
                        f"Name a field of '{listed.name}' as row.<name>.",
                    )
        # A name that the template sets itself, such as the name of a loop, is declared.
        for name in sorted(undeclared - constants.ROOTS):
            yield (
                key,
                f"'{name}' names nothing. A prompt or a value reads only record, workflow, "
                "workspace, now, duration and time. Name a field as record.<name>, and an input "
                "or an earlier output as workflow.<name>.",
            )
        reads = list(template.find_all(nodes.Getattr))
        # ``record.product.profile`` holds ``record.product``. Only the whole read counts.
        held = {id(read.node) for read in reads}
        for read in reads:
            if id(read) in held:
                continue
            root, path = spec.split_read(read)
            if root not in ("workflow", "record"):
                continue
            if root == "workflow":
                given = any(path[0] in values for _, values in uses)
            else:
                for record, _ in uses:
                    yield from check_stored_field(record, records, ".".join(path), key)
                given = any(record and has_field(record, path, records) for record, _ in uses)
            if not given:
                yield (
                    key,
                    f"'{root}.{'.'.join(path)}' names a value that no input, field or "
                    "earlier output gives. Name an input or an earlier output as "
                    "workflow.<name>, and a field of the record as record.<name>.",
                )
        return template


def list_templates(value, key):
    """Each text inside the JSON ``value`` at ``key``, each a template, with the key of its
    place, such as ``with.post.posts.0.content``."""
    match value:
        case str():
            yield key, value
        case dict():
            for name, inner_value in value.items():
                yield from list_templates(inner_value, f"{key}.{name}")
        case list():
            for index, inner_value in enumerate(value):
                yield from list_templates(inner_value, f"{key}.{index}")


def check_output_value(output, key, declaration, records, uses):
    """Yield a refusal for each template in the ``value`` of ``output`` at ``key``, as
    ``check_template`` gives them. ``uses`` holds the record and the values of each step
    that fills the output. A list of maps gives one row for each map, so yield a refusal
    when ``declaration``, the part that gives the type of the output, is no ``many`` list
    of a record of ``records``, and one for each key of a map that names no field of that
    record. ``declaration`` is None when nothing gives the type, and the output takes its
    own refusal for that."""
    for path, text in list_templates(output.value, key):
        yield from check_template(text, path, records, uses)

    if type(output.value) is list and declaration:
        record = records.get(declaration.type)

        if declaration.many and record:
            fields = {field.name for field in record.fields}

            for index, row in enumerate(output.value):
                for name in row:
                    yield from check_stored_field(
                        record, records, name, f"{key}.{index}.{name}", is_write=True
                    )
                for name in sorted(row.keys() - fields):
                    yield (
                        f"{key}.{index}.{name}",
                        f"The record '{record.name}' has no field '{name}'. "
                        f"Name a field of '{record.name}'.",
                    )
        else:
            yield (
                key,
                f"A list of maps gives rows, and the output '{output.name}' does not list "
                "the rows of a record. Give the output the name of a 'many' field that "
                "lists a record, or give 'value' one text.",
            )


class Installation:
    """The manifests that one Druks holds together, and what a name in them can point
    to: a Step file, a Workflow file, a service with its secret fields and its client, and
    an event with its fields."""

    def __init__(self, manifests: dict[Path, spec.Manifest], lint: bool) -> None:
        self.manifests = manifests
        self.lint = lint
        self.steps = {
            manifest.name: manifest for manifest in manifests.values() if manifest.kind == "Step"
        }
        self.workflows = {
            manifest.name: manifest
            for manifest in manifests.values()
            if manifest.kind == "Workflow"
        }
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
        self.secret_fields = {
            manifest.name: {secret.name for secret in manifest.secrets}
            for manifest in manifests.values()
            if manifest.kind == "Service"
        } | self.python_services
        self.service_files = {
            manifest.name for manifest in manifests.values() if manifest.kind == "Service"
        }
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
        # The first Watcher file of each event.
        self.watchers = {}
        for manifest in manifests.values():
            if manifest.kind == "Watcher":
                self.watchers.setdefault(manifest.emits.name, manifest)
        # The event of each watcher on a sign-in: an event of the person who signed in. The
        # watcher of a service whose card takes a key or a sign-in client can also poll the
        # card, so ``get_sign_in_events`` says when its event is one of these.
        self.sign_in_events = {
            name: watcher
            for name, watcher in self.watchers.items()
            if watcher.watches in self.sign_in_services
            and watcher.watches not in self.key_or_sign_in_services
        }
        # The first file of each name, and the first record of each name in each App
        # file. The app is part of what identifies a row, so two files can each have a
        # record of one name.
        self.holders = {}
        self.record_holders = {}
        for path, manifest in manifests.items():
            self.holders.setdefault(manifest.name, path)
            if manifest.kind == "App":
                for number, record in enumerate(manifest.records):
                    self.record_holders.setdefault((path, snake_name(record.name)), number)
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
        # Each workflow of the installation by its kind, with the kinds that start it. A
        # workflow of an App file is ``<app>.<name>``, and a Workflow file is its name.
        callers = dict(self.workflows)
        starters = {
            name: set(workflow.runs.on_workflow_finished)
            for name, workflow in self.workflows.items()
        }
        for app in manifests.values():
            if app.kind == "App":
                named = {workflow.name for workflow in app.workflows}
                fields_by_record = {record.name: record.fields for record in app.records}
                for workflow in app.workflows:
                    watched = {
                        change.partition(".")[0] for change in workflow.runs.on_record_change
                    }
                    callers[f"{app.name}.{workflow.name}"] = workflow
                    starters[f"{app.name}.{workflow.name}"] = {
                        # A name of a workflow of the file means that workflow, and else
                        # a Workflow file.
                        *(
                            f"{app.name}.{name}" if name in named else name
                            for name in workflow.runs.on_workflow_finished
                        ),
                        # A workflow starts the workflows that listen to its record, and
                        # never itself that way.
                        # Its steps can also change the rows that its record lists.
                        *(
                            f"{app.name}.{other.name}"
                            for other in app.workflows
                            if other.name != workflow.name
                            and (
                                other.record in watched
                                or any(
                                    field.many and field.type in watched
                                    for field in fields_by_record.get(other.record, ())
                                )
                            )
                        ),
                    }
        # Each input of a Workflow file that a ``forEach`` gives, with the name of the file.
        self.item_inputs = set()
        for kind, workflow in callers.items():
            for step in workflow.steps:
                if step.uses in self.workflows:
                    starters[step.uses].add(kind)
                    self.item_inputs.update((step.uses, name) for name in step.for_each)
        # The check sorts the starts of the installation once, and the first workflow of
        # a circle takes its refusal.
        self.circle = find_circle(starters)

    def list_refusals(self) -> list[str]:
        """One line for each name that is taken, or that points to nothing."""
        refusals = []
        for path, manifest in self.manifests.items():
            found = []
            holder = self.holders[manifest.name]
            if holder != path:
                found.append(
                    (
                        "name",
                        f"The name '{manifest.name}' is taken by {holder}. An installation "
                        "has one part of each name. Give this one another name.",
                    )
                )
            match manifest.kind:
                case "App":
                    found += self.check_app(path, manifest)
                case "Workflow":
                    found += self.check_workflow_file(manifest)
                case "Step":
                    found += self.check_step(manifest)
                case "Service":
                    found += self.check_service(manifest)
                case "Watcher":
                    found += self.check_watcher(manifest)
            refusals += [f"{path}: {key}: {reason}" for key, reason in found]
        return refusals

    def check_type(self, entry, key, records):
        if entry.type and entry.type not in {*constants.TYPES, *records, *self.secret_fields}:
            yield (
                f"{key}.type",
                f"'{entry.type}' names no type, no record of the app and no service. Use "
                f"{', '.join(constants.TYPES)}, or the name of a record or a service.",
            )
        elif (
            entry.type in records
            # A record named like a service is refused by its name.
            and entry.type not in self.secret_fields
            and not entry.many
            and not records[entry.type].key_field
        ):
            # A value that links to one row holds the key of the row.
            yield (
                f"{key}.type",
                f"'{entry.name}' links to the record '{entry.type}', and '{entry.type}' has "
                "no key, so no value names one of its rows. Give "
                f"'{entry.type}' a field with 'key: true'.",
            )
        elif entry.type in self.granted_account_services:
            if entry.choices:
                yield (
                    f"{key}.choices",
                    f"'{entry.name}' has 'choices', and the accounts of the service "
                    f"'{entry.type}' are its choices. Remove 'choices'.",
                )
        elif entry.type in self.secret_fields and entry.type not in self.sign_in_services:
            yield (
                f"{key}.type",
                f"'{entry.type}' is a service that nobody signs in to and that lists no "
                "accounts, so it cannot type a field. Type the field with a service that "
                "people sign in to, or with one that lists accounts.",
            )
        elif entry.type in records and spec.holds_a_sign_in(records[entry.type], records):
            yield (
                f"{key}.type",
                f"'{entry.name}' is typed with the record '{entry.type}', and the key of "
                f"'{entry.type}' is a sign-in. A row with a sign-in belongs to the person who "
                "signed in, so no other row and no value names it. Type "
                f"'{entry.name}' with another record, or make '{entry.type}' the record of "
                "the workflow.",
            )

    def check_value(self, value, key, records):
        """Check the type of an input or an output, and of each field inside its
        ``fields``. A field of a record holds no fields."""
        yield from self.check_type(value, key, records)
        for index, field in enumerate(value.fields):
            if not field.is_typed:
                yield (
                    f"{key}.fields.{index}",
                    f"The field '{field.name}' has no type. Give it a 'type', 'choices' or "
                    "'fields'.",
                )
            yield from self.check_value(field, f"{key}.fields.{index}", records)

    def check_default(self, entry, declaration, key, records):
        """The ``default`` of the input ``entry`` fits ``declaration``, the part that
        gives its type."""
        if "default" in entry.model_fields_set:
            # The file gives a default as JSON. Strict JSON takes a time as a text, and
            # refuses a number as a text.
            try:
                pydantic.TypeAdapter(value_type(declaration, records) | None).validate_json(
                    json.dumps(entry.default), strict=True
                )
            except pydantic.ValidationError:
                yield (
                    f"{key}.default",
                    f"The default {json.dumps(entry.default)} of the input '{entry.name}' "
                    "does not fit its type, its choices or its limits. Give a default "
                    "that fits, or remove it.",
                )

    def check_sign_in_input(self, entry, key):
        """Only a person names a sign-in: in the call of a start or an add, among the
        sign-ins of that person."""
        if entry.type in self.sign_in_services:
            if "default" in entry.model_fields_set:
                yield (
                    f"{key}.default",
                    f"The input '{entry.name}' is typed with the service '{entry.type}' and "
                    "has a default. A default would name the sign-in of one person for "
                    "each person who starts the workflow. Remove the default.",
                )
            if entry.many:
                yield (
                    f"{key}.many",
                    f"The input '{entry.name}' is typed with the service '{entry.type}' and "
                    "holds more than one sign-in. A box holds one sign-in of a service. "
                    "Remove 'many'.",
                )

    def check_sign_in_answer(self, answer, key, sign_ins):
        """An agent or a script never names a sign-in. ``sign_ins`` holds the key of the
        record of the workflow when that key is a sign-in, because an answer with its name
        writes it."""
        if answer.type in self.sign_in_services or answer.name in sign_ins:
            yield (
                key,
                f"The output '{answer.name}' would give a sign-in, and only the person who "
                "signed in names a sign-in. Give the output another name and another type.",
            )

    def check_empty_items(self, name, key, steps, reader):
        """Refuse ``reader``, which takes a list with no empty item, when it reads the
        list ``name`` that a ``forEach`` step of ``steps`` gives from an optional output
        of its Workflow file. ``steps`` are the steps that can end before the reader
        reads. A called workflow that gave no value for the output has a null at its
        place in the list. The step joins the lists of an output with ``many``, so that
        list has no null."""
        for step in steps:
            called = self.workflows.get(step.uses)
            if not (step.for_each and called):
                continue
            joined = {
                output.name
                for output in called.list_typed_outputs(self.steps, self.workflows)
                if output.many
            }
            if name not in joined and any(
                output.name == name and output.optional for output in called.outputs
            ):
                yield (
                    key,
                    f"'{name}' can hold an empty item, because '{step.name}' has 'forEach' and "
                    f"'{step.uses}' does not always give it. {reader} takes no empty item. "
                    f"Remove 'optional' from the output '{name}' of the Workflow file "
                    f"'{step.uses}'.",
                )

    def check_access(self, access, key, sign_ins, *, has_repository):
        """Each entry of ``access`` is a service, or a service and one of its names with
        a dot between them. ``sign_ins`` gives the service of each value that can give a
        sign-in to a box, by its name: the key of the record, the input of a workflow on
        a sign-in, or an input of a Step file. With ``has_repository``, the repository of
        the workflow gives the box its GitHub token, so GitHub needs no such value."""
        for entry in access:
            slug, _, name = entry.partition(".")
            if slug not in self.secret_fields:
                yield (
                    key,
                    f"'{entry}' names the service '{slug}', and no such service exists. "
                    "Name a service that people sign in to.",
                )
            elif slug not in self.sign_in_services:
                yield (
                    key,
                    f"People do not sign in to '{slug}'. 'access' names a service that "
                    f"people sign in to. Name a secret field of '{slug}' in 'secrets'.",
                )
            elif slug not in sign_ins.values() and not (has_repository and slug == Github.slug):
                repository = ""
                if slug == Github.slug:
                    repository = (
                        " For GitHub, a field or an input of the type 'repository' also "
                        "gives the box a token, for that repository."
                    )
                yield (
                    key,
                    f"Nothing gives the box a sign-in to '{slug}'. A box gets the sign-in "
                    "that the key of the record holds when the key is typed with the "
                    "service, the input typed with the service of a workflow that takes "
                    "the event of a watcher on a sign-in, or such an input of a Step file. "
                    "Each other workflow with no record gets no sign-in, because each "
                    f"person who can use it sees its runs.{repository} Add such a key or "
                    f"such an input, or remove '{entry}'.",
                )
            elif not self.sign_in_services[slug]:
                yield (
                    key,
                    f"The service '{slug}' declares no host. A box sends a sign-in only to "
                    "the host of its service. Name a service that declares a host.",
                )
            else:
                yield from self.check_access_name(slug, name, key)

    def check_access_name(self, slug, name, key):
        """``name`` is what an entry of ``access`` writes after the service ``slug``, or
        empty for the service alone. A service that gives names takes one of them."""
        service_names = self.access_names[slug]
        listed = f"Its names are: {', '.join(sorted(service_names))}."
        if name and name not in service_names:
            yield (
                key,
                f"The service '{slug}' has no access named '{name}'. "
                + (listed if service_names else f"It gives no names. Write only '{slug}'."),
            )
        elif service_names and not name:
            yield (
                key,
                f"'{slug}' alone names no access, so the token would permit each thing "
                f"that the sign-in grants. Write a dot and a name after it. {listed}",
            )

    def check_secret(self, secret, key):
        slug, _, field = secret.partition(".")
        if not field:
            yield (
                key,
                f"'{secret}' has no dot. A secret is a secret field of a service, such as "
                "cloudflare.api_token. To give the box a sign-in, name its service in "
                "'access', such as gmail.read.",
            )
        elif slug not in self.secret_fields:
            yield (
                key,
                f"'{secret}' names the service '{slug}', and no such service exists. Name "
                "a service of Druks or a Service file.",
            )
        elif field not in self.secret_fields[slug]:
            yield (
                key,
                f"'{field}' is not a secret field of the service '{slug}'. Its secret "
                f"fields are: {', '.join(sorted(self.secret_fields[slug])) or 'none'}.",
            )
        elif slug in self.services_no_box_holds:
            yield (
                key,
                f"Druks gives no secret of the service '{slug}' to a box. A box holds a "
                "secret only of a service that declares a host and has no key that issues "
                "tokens. Name such a service.",
            )

    def check_columns(self, record, key, records_with_pages, records):
        """Refuse each entry of the ``columns`` of ``record`` that a list cannot show, and
        ``columns`` that leave out the key of a record with a page for each row and no
        title. An entry names a field or ``status``, or it is a path through a ``many``
        field typed with a record to one plain value of the listed rows. Its
        ``description`` is the small line under the value, and reads the fields that the
        line under a number of ``metrics`` reads. ``status`` and a list of rows have none.
        The list shows the title in place of the key, so the entry of that key takes no
        ``label`` and no ``description``."""
        fields = record.fields_by_name
        names = [column.field for column in record.columns]
        title = record.title_field
        record_key = record.key_field
        has_title_for_key = bool(title and record_key and not record_key.title)
        for index, column in enumerate(record.columns):
            name = column.field
            if has_title_for_key and name == record_key.name:
                for option, value in (("label", column.label), ("description", column.description)):
                    if value:
                        yield (
                            f"{key}.{index}.{option}",
                            f"The list shows the title '{title.name}' in place of the key "
                            f"'{name}'. Remove '{option}' from '{name}'.",
                        )
            elif column.description:
                option = f"{key}.{index}.description"
                if name == "status":
                    yield option, "Status has its own line. Remove 'description' from 'status'."
                elif name in fields and fields[name].many and fields[name].type in records:
                    yield (
                        option,
                        f"'{name}' shows one chip for each row. Remove 'description', or "
                        "name one value of the rows as a path.",
                    )
                else:
                    yield from check_plain_field_template(
                        column.description, option, "record", fields
                    )
            if name in names[:index]:
                yield (
                    key,
                    f"The column '{name}' of '{record.name}' is here twice. Name it once.",
                )
                continue
            shown = fields.get(name)
            if "." in name:
                first, _, last = name.partition(".")
                field = fields.get(first)
                if not field or not field.many or field.type not in records:
                    yield (
                        key,
                        f"'{first}' in '{name}' lists no rows. Start with a 'many' field "
                        "of a record type.",
                    )
                    continue
                shown = records[field.type].fields_by_name.get(last)
                if not shown or not shown.holds_one_plain_value:
                    yield (
                        key,
                        f"'{last}' in '{name}' gives no single value. End at a field of "
                        f"'{field.type}' that holds one text, number, true or false, or time.",
                    )
                    continue
            elif name != "status" and not shown:
                yield (
                    key,
                    f"The column '{name}' of '{record.name}' is no field of the record. Name "
                    "a field of the record, or 'status'.",
                )
            if shown and shown.type == "markdown":
                yield (
                    key,
                    f"The column '{name}' of '{record.name}' is a markdown field, and a cell "
                    "of a list holds one line. Remove the column, or give the field the type "
                    "'text'.",
                )
        if (
            record.columns
            and record.name in records_with_pages
            and record_key
            and record_key.name not in names
            # Druks puts a title first when ``columns`` leaves it out, and it links the row.
            and not title
        ):
            yield (
                key,
                f"The columns of '{record.name}' leave out its key '{record_key.name}'. The "
                "key links a row of the list to its page. Add the key to 'columns'.",
            )

    def check_views(self, app, records):
        """A record takes each kind of view once. Refuse a view of the app whose ``name``
        a record or the address of a list has, and one whose ``rows`` names no record."""
        tables = []
        for number, record in enumerate(app.records):
            key = f"records.{number}.views"
            seen = set()
            for index, view in enumerate(record.views):
                if view.kind in seen:
                    yield key, f"The record has more than one {view.kind}. Give '{view.kind}' once."
                    continue
                seen.add(view.kind)
                view_key = f"{key}.{index}.{view.kind}"
                if view.table:
                    tables.append((record, view.table, view_key))
                elif view.chart:
                    yield from self.check_chart(record, view.chart, view_key)
                elif view.timeline:
                    yield from self.check_timeline(record, view.timeline, view_key)
                else:
                    yield from self.check_calendar(record, view.calendar, view_key, records)

        record_paths = {snake_name(name) for name in records}
        for index, view in enumerate(app.views):
            key = f"views.{index}"
            if view.name in records or view.name in record_paths:
                yield (
                    f"{key}.name",
                    f"'{view.name}' names a record or the address of its pages. Give the "
                    "view another name.",
                )
            if view.table.rows in records:
                tables.append((records[view.table.rows], view.table, f"{key}.table"))
            else:
                yield (
                    f"{key}.table.rows",
                    f"'{view.table.rows}' names no record of the app. Name one of its records.",
                )

        subjects = app.subjects
        for record, table, key in tables:
            yield from self.check_table(record, table, key, records, subjects)

    def check_chart(self, record, chart, key):
        """A chart needs one category field and one or more number fields, each named
        once. A pie takes one number field."""
        fields = record.fields_by_name
        category = fields.get(chart.categories)
        if (
            not category
            or not category.holds_one_plain_value
            or category.type in ("boolean", "markdown")
        ):
            yield (
                f"{key}.categories",
                f"'{chart.categories}' gives no single category. Name a field "
                "that holds one text, number or time. A markdown field gives no category.",
            )
        if chart.kind == "pie" and len(chart.series) != 1:
            yield f"{key}.series", "A pie takes one series. Name one number field."
        for position, name in enumerate(chart.series):
            field = fields.get(name)
            if not field or field.many or field.type != "number":
                yield (
                    f"{key}.series.{position}",
                    f"'{name}' gives no single number. Name a field of type 'number'.",
                )
            elif name in chart.series[:position]:
                yield (
                    f"{key}.series.{position}",
                    f"'{name}' occurs twice in series. Name it once.",
                )

    def check_timeline(self, record, timeline, key):
        """A timeline needs one time field on the row itself."""
        field = record.fields_by_name.get(timeline.time)
        if not field or field.many or field.type != "time":
            yield (
                f"{key}.time",
                f"'{timeline.time}' gives no single time. Name one field of type "
                "'time' of the record.",
            )

    def check_calendar(self, record, calendar, key, records):
        """A calendar needs a time on the row or on the rows that it lists."""
        name = calendar.time
        first, dot, last = name.partition(".")
        field = record.fields_by_name.get(first)
        if dot:
            if not field or not field.many or field.type not in records:
                yield (
                    f"{key}.time",
                    f"'{first}' in '{name}' lists no rows. Start with a 'many' field "
                    "of a record type.",
                )
                return
            field = records[field.type].fields_by_name.get(last)
        if not field or field.many or field.type != "time":
            yield (
                f"{key}.time",
                f"'{name}' gives no single time. Name one field of type 'time'.",
            )

    def check_table(self, record, table, key, records, subjects):
        """A group needs a field with choices, a time, a link to one row, or ``status``
        on a record with a workflow. Each name of ``sort`` needs a field with one plain
        value, and ``sort`` names a field once. A ``-`` reverses its order."""
        fields = record.fields_by_name
        if table.group == "status":
            if record.name not in subjects:
                yield (
                    f"{key}.group",
                    f"No workflow works on '{record.name}'. Remove 'group: status' or "
                    "give the record a workflow.",
                )
        elif table.group:
            group = fields.get(table.group)
            if (
                not group
                or group.many
                or not (
                    group.type in records
                    or group.type == "time"
                    or (group.choices and group.holds_one_plain_value)
                )
            ):
                yield (
                    f"{key}.group",
                    f"'{table.group}' cannot group rows. Name a single field with "
                    "'choices', a time or a link to one row.",
                )
        names = [entry.removeprefix("-") for entry in table.sort]
        for position, name in enumerate(names):
            field = fields.get(name)
            if not field or not field.holds_one_plain_value or field.type == "markdown":
                yield (
                    f"{key}.sort.{position}",
                    f"'{table.sort[position]}' cannot order rows. Name a counted field or a "
                    "field that holds one text, number, true or false, or time. A markdown "
                    "field cannot order rows.",
                )
            elif name in names[:position]:
                yield f"{key}.sort.{position}", f"'{name}' occurs twice in sort. Name it once."

    def check_events(self, on_event, key):
        """Check each event and its templates."""
        for name, event in on_event.items():
            if name not in self.events:
                yield (
                    key,
                    f"'{name}' names no event. Name an event that a webhook of Druks "
                    "publishes, such as github.repo_pushed, or the event of a Watcher file.",
                )
                continue
            event_key = f"{key}.{name}"

            for path, text in list_templates(event.model_dump(exclude_unset=True), event_key):
                yield from check_event_template(text, path, name, self.events[name])

    def check_script(self, script, shell, key, fix="Correct it.", used_imports=()):
        """Yield a refusal when the script does not parse, with ``fix`` after the reason.
        With the lint, yield one for each finding of ruff or shellcheck in a script that
        parses. Ruff counts each import of ``used_imports``, such as
        ``acme_orders.watchers.poll``, as used. A script with no ``shell`` is bash."""
        if shell == "python":
            linter = constants.RUFF
            if used_imports:
                # The JSON of a list of names is a list of TOML too. Only ruff 0.7.0 and
                # newer take the setting, so a script with no such import does not give it.
                allowed = f"lint.pyflakes.allowed-unused-imports = {json.dumps(used_imports)}"
                linter = [*linter, "--config", allowed]
            try:
                compile(script, key, "exec")
            except SyntaxError as error:
                yield key, f"Line {error.lineno} is not Python: {error.msg}. {fix}"
                return
            except (RecursionError, MemoryError):
                yield (
                    key,
                    "The code holds too many expressions inside each other for Python to "
                    f"read. {fix}",
                )
                return
        else:
            linter = constants.SHELLCHECK
            parsed = subprocess.run(
                ["bash", "-n"],
                input=script,
                capture_output=True,
                text=True,
                env={**os.environ, "LC_ALL": "C"},
            )
            # bash also writes a warning about a script that parses. Only the exit
            # code says that it does not.
            if parsed.returncode:
                line, reason = re.search(r"line (\d+): (.*)", parsed.stderr).groups()
                yield key, f"Line {line} is not bash: {reason}. {fix}"
                return
        if self.lint:
            tool = linter[0]
            try:
                linted = subprocess.run(linter, input=script, capture_output=True, text=True)
            except FileNotFoundError as error:
                raise ManifestError(
                    f"{tool} is not installed, and 'druks check manifest' lints each "
                    f"{shell or 'bash'} script with it. Install {tool}, or pass --no-lint."
                ) from error
            try:
                findings = json.loads(linted.stdout)
            except json.JSONDecodeError as error:
                reason = linted.stderr.strip().partition("\n")[0]
                raise ManifestError(
                    f"{tool} did not lint the script of '{key}': {reason}. Install a newer "
                    f"{tool}, or pass --no-lint."
                ) from error
            for finding in findings:
                if shell == "python":
                    line, code = finding["location"]["row"], finding["code"]
                else:
                    line, code = finding["line"], f"SC{finding['code']}"
                yield key, f"Line {line}: {tool} {code}: {finding['message']}"

    def check_app(self, path, app):
        """Check one App file, including its name, package, records, views, navigation,
        workflows and instructions."""
        records = {record.name: record for record in app.records}
        records_with_pages = app.records_with_pages
        # Each listed record, with the field of each owner that lists it.
        owners = {}
        for record in app.records:
            for field in record.fields:
                if field.many and field.type in records and field.type != record.name:
                    owners.setdefault(field.type, {})[record.name] = field.name
        yield from self.check_app_name(app)
        yield from self.check_package(path, app)
        yield from self.check_counted_fields(app, records)
        yield from self.check_metrics(app, "app", "metrics")
        yield from self.check_views(app, records)
        navigable_names = app.navigable_names
        seen = set()
        for index, name in enumerate(app.navigation):
            if name not in navigable_names:
                yield (
                    f"navigation.{index}",
                    f"'{name}' names no view and no record with a page. Name a view of the "
                    "app, or a record with a workflow or an editable field.",
                )
            elif name in seen:
                yield f"navigation.{index}", f"'{name}' occurs twice in navigation. Name it once."
            seen.add(name)
        subjects = app.subjects
        for number, record in enumerate(app.records):
            yield from self.check_record_name(path, app, number, record)
            yield from self.check_metrics(record, "record", f"records.{number}.metrics")
            if record.url:
                yield from check_plain_field_template(
                    record.url, f"records.{number}.url", "record", record.fields_by_name
                )
                # The check reads only the text before the first expression of the template.
                start = record.url.partition("{")[0]
                if start and not ABSOLUTE_URL.match(start):
                    yield (
                        f"records.{number}.url",
                        f"'{start}' starts no web address. Start 'url' with http:// or https://.",
                    )
            for option, value in (("url", record.url), ("metrics", record.metrics)):
                if value and record.name not in records_with_pages:
                    yield (
                        f"records.{number}.{option}",
                        f"A row of '{record.name}' has no page, and only the page of a row "
                        f"shows '{option}'. Remove '{option}', or give the record a workflow "
                        "or an editable field.",
                    )
            # The page of a row shows the list of each record that the row lists.
            shown_on = records_with_pages & {record.name, *owners.get(record.name, {})}
            if record.views and not shown_on:
                yield (
                    f"records.{number}.views",
                    f"No page reads the 'views' of '{record.name}'. Remove 'views', or give "
                    "the record a workflow or an editable field.",
                )
            for index, field in enumerate(record.fields):
                field_key = f"records.{number}.fields.{index}"
                if field.is_status and record.name not in subjects:
                    yield (
                        f"{field_key}.status",
                        f"No workflow works on '{record.name}'. Remove 'status' or give the "
                        "record a workflow.",
                    )
                yield from self.check_field(record, field, field_key, records)
            if record.title_field and record.name in subjects and not record.saves:
                key = record.key_field
                if not key or key.title or key.type not in ("text", "slug") or key.choices:
                    yield (
                        f"records.{number}.fields",
                        "Druks makes the key from the title. Give the record a separate "
                        "text or slug key without choices.",
                    )
            yield from self.check_columns(
                record, f"records.{number}.columns", records_with_pages, records
            )
        circle = find_circle(owners)
        if circle:
            # Each record of the circle lists the next one, and the last is the first.
            chain = ", ".join(f"'{first}' lists '{second}'" for first, second in pairwise(circle))
            yield (
                f"records.{list(records).index(circle[0])}",
                f"These records list each other with no end: {chain}. Remove one of "
                "these 'many' fields.",
            )
        for number, record in enumerate(app.records):
            if record.saves:
                yield from self.check_saves(record, f"records.{number}.saves", records, owners)
            if record.guest_field and (record.saves or record.name not in app.subjects):
                yield (
                    f"records.{number}.fields",
                    f"Nothing fills the guest field '{record.guest_field.name}'. Druks "
                    f"fills it when a guest adds a row, and nobody adds a row of "
                    f"'{record.name}': a person adds rows only to a record that a workflow "
                    "works on and that has no 'saves'. Give the record such a workflow, "
                    "or remove the field.",
                )
        named = {workflow.name: workflow for workflow in app.workflows}
        for number, workflow in enumerate(app.workflows):
            place = f"workflows.{number}."
            record = records.get(workflow.record)
            if workflow.record and not record:
                yield (
                    f"{place}record",
                    f"'{workflow.record}' names no record of the app. Name one of its "
                    "records, or add the record.",
                )
                continue
            yield from self.check_workflow(
                workflow,
                place,
                record,
                records,
                app.instructions,
                named,
                f"{app.name}.{workflow.name}",
            )
            yield from self.check_finished(workflow, place, record, records, named)
            yield from self.check_events_of_people(workflow, place, record, records)
        yield from self.check_add_forms(app, records)
        yield from self.check_instructions(app.instructions, app.workflows, records)
        yield from self.check_keyless_lists(app, records)

    def check_counted_fields(self, app, records):
        """Check each counted field of a record and of the app. Refuse counted fields
        that count each other in a circle."""
        reads = {}
        keys = {}
        for number, record in enumerate(app.records):
            for index, field in enumerate(record.fields):
                if field.is_counted:
                    name = f"{record.name}.{field.name}"
                    key = f"records.{number}.fields.{index}"
                    keys[name] = f"{key}.{field.count_key}"
                    reads[name] = yield from self.check_counted_field(field, key, record, records)
        if circle := find_circle(reads):
            yield (
                keys[circle[0]],
                f"These fields count each other: {' -> '.join(circle)}. "
                "Make one of them count a field that a table holds.",
            )
        for index, field in enumerate(app.fields):
            key = f"fields.{index}"
            if field.is_status:
                yield f"{key}.status", "The app has no row. Remove 'status' from this field."
            if field.is_image:
                yield (
                    f"{key}.image",
                    "An app has no picture field. Put 'image' on a file of a record.",
                )
            if field.is_hidden:
                yield (
                    f"{key}.hidden",
                    "Druks shows a field of the app only where the file names it. Remove 'hidden'.",
                )
            if field.is_counted:
                yield from self.check_counted_field(field, key, holder=None, records=records)
            else:
                yield (
                    key,
                    "The app has no row. Give a number with 'count', 'sum', 'max' or 'median'.",
                )

    def check_metrics(self, holder: spec.App | spec.Record, root: str, key: str):
        """Check the ``metrics`` of ``holder``, the app or a record. An entry names a
        field of the holder that a list shows in a cell, and ``metrics`` names a field
        once. Its description reads only ``root``, ``app`` or ``record``, and through it
        each field that holds one plain value."""
        fields = {field.name: field for field in holder.fields}
        names = [metric.field for metric in holder.metrics]

        for index, metric in enumerate(holder.metrics):
            field_key = f"{key}.{index}.field"
            if metric.field not in fields:
                yield (
                    field_key,
                    f"The {root} has no field '{metric.field}'. Name a field of the {root}.",
                )
            elif fields[metric.field].type == "markdown":
                yield (
                    field_key,
                    f"'{metric.field}' holds markdown. Name a field that a list column can show.",
                )
            elif metric.field in names[:index]:
                yield field_key, f"'{metric.field}' occurs twice in metrics. Name it once."
            yield from check_plain_field_template(
                metric.description, f"{key}.{index}.description", root, fields
            )

    def check_counted_field(self, field, key, holder, records):
        """Check the path, the filters and the ``days`` of the counted ``field`` of
        ``holder``, which is None for a field of the app. ``days`` reads when Druks added
        a row. An answer adds each row of a list with no key again, and with it the rows
        that it lists. Give the counted fields that it reads, as ``<record>.<field>``."""
        dependencies = set()
        try:
            visited, last_field = field.find_count_path(holder, records)
        except ManifestError as error:
            yield f"{key}.{field.count_key}", str(error)
            return dependencies

        target = visited[-1]
        above = [target] if field.days else []
        # Records that list each other have a refusal of their own.
        seen = set()
        while above:
            listed = above.pop()
            if listed.name in seen:
                continue
            seen.add(listed.name)
            owners = [record for record in records.values() if record.find_list_of(listed)]
            if owners and not listed.key_field:
                yield (
                    f"{key}.days",
                    f"The record '{listed.name}' has no key, so an answer replaces all the rows "
                    f"of its list, and 'days' counts each row of '{target.name}' as new. Give "
                    f"'{listed.name}' a field with 'key: true'.",
                )
            above.extend(owners)
        if last_field and last_field.is_counted:
            dependencies.add(f"{target.name}.{last_field.name}")
        fields = target.fields_by_name
        # A filter compares a text, a number, true or false, or a link to a row.
        texts = ("text", "markdown", "slug", "repository", "agent", *self.granted_account_services)
        kinds = dict.fromkeys(texts, "text")
        kinds |= {"number": "number", "boolean": "boolean"} | {name: name for name in records}
        for name in field.where:
            filter_key = f"{key}.where.{name}"
            column = fields.get(name)

            if not column or column.many or (column.type or "text") not in kinds:
                yield (
                    filter_key,
                    f"'{name}' names no value of '{target.name}' that a filter compares. Name "
                    f"a field of '{target.name}' that holds a text, a number, true or false, "
                    "or a link to a row.",
                )
                continue
            if column.is_counted:
                dependencies.add(f"{target.name}.{name}")
            kind = kinds[column.type or "text"]
            try:
                expected = field.get_where_value(name, holder)
            except ManifestError as error:
                yield filter_key, str(error)
                continue
            if type(expected) is spec.Field:
                if expected.is_counted:
                    dependencies.add(f"{holder.name}.{expected.name}")
                # A list of rows matches a link to one of them.
                is_list = expected.many and expected.type in records
                if kinds.get(expected.type or "text") != kind or (expected.many and not is_list):
                    yield (
                        filter_key,
                        f"'{name}' of '{target.name}' and '{expected.name}' of '{holder.name}' "
                        "do not compare. Compare a text with a text, a number with a number, "
                        "and a link with a link to the same record or with a list of it.",
                    )
                continue
            try:
                pydantic.TypeAdapter(value_type(column, records)).validate_json(
                    json.dumps(expected), strict=True
                )
            except pydantic.ValidationError:
                yield (
                    filter_key,
                    f"The value {json.dumps(expected)} does not fit the field '{name}' of "
                    f"'{target.name}'. Give a value of its type and its choices.",
                )
        return dependencies

    def check_app_name(self, app):
        if app.name in RESERVED_NAMES:
            yield (
                "name",
                f"An app cannot take the name '{app.name}'. The dashboard has its own page "
                f"at /{app.name}. Give the app another name.",
            )
        if app.name in self.python_apps:
            yield (
                "name",
                f"An installed Python app has the name '{app.name}'. An App file cannot "
                "take it. Give the app of the file another name.",
            )
        actions = [
            *(
                f"{action}_{snake_name(record.name)}"
                for record in app.records
                for action in ("add", "edit", "remove", "list")
            ),
            *(f"start_{workflow.name}" for workflow in app.workflows),
        ]
        doubled = next((name for name in actions if name.startswith(f"{app.name}_")), None)
        if doubled:
            yield (
                "name",
                f"The action '{doubled}' of the app starts with the name of the app, "
                f"'{app.name}'. Druks puts the name of the app before each action, so it "
                "cannot tell the two apart. Give the app another name.",
            )

    def check_package(self, path, app):
        """Check the package that ``python`` names. An App file makes the tables and the
        services of its app, so the package holds none."""
        if app.python and self.package_holders[app.python] != path:
            yield (
                "python",
                f"The package '{app.python}' is the package of {self.package_holders[app.python]}. "
                "A package belongs to one app. Name another package, or remove 'python'.",
            )
        if app.python:
            # Python finds a top-level package and lists its modules without importing
            # it, so the check runs no code of the app.
            found = importlib.util.find_spec(app.python)
            if found and found.submodule_search_locations:
                folders = found.submodule_search_locations
                modules = {module.name for module in pkgutil.iter_modules(folders)}
                if "services" in modules:
                    yield (
                        "python",
                        f"The package '{app.python}' has a 'services' module. Each service "
                        "is its own package or a Service file. Move the service out of the "
                        "package.",
                    )
                if "models" in modules:
                    yield (
                        "python",
                        f"The package '{app.python}' has a 'models' module. The App file "
                        "makes the tables of the app. Make each table a record of the file.",
                    )
                if "manifest" in modules:
                    yield (
                        "python",
                        f"The package '{app.python}' has a 'manifest' module. Druks makes "
                        f"'{app.python}.manifest' with the classes of the file. Give the "
                        "module another name.",
                    )
                if any((Path(folder) / "migrations").is_dir() for folder in folders):
                    yield (
                        "python",
                        f"The package '{app.python}' has a 'migrations' folder. The App "
                        "file makes the tables of the app. Remove the folder.",
                    )
            else:
                yield (
                    "python",
                    f"'{app.python}' names no installed package. Install the package, or "
                    "remove 'python'.",
                )

    def check_record_name(self, path, app, number, record):
        """Refuse a record name that another part of the installation holds: another
        record of the file, a table of another App file, a route of Druks, or a
        service. Another app can have a record or a subject of the same name."""
        key = f"records.{number}.name"
        subject_type = snake_name(record.name)
        if self.record_holders[path, subject_type] != number:
            yield (
                key,
                f"The record name '{record.name}' is taken by another record of this "
                f"file. A file has one record of each name, because '{subject_type}' is "
                "the type of its runs and the name of its table. Give this record "
                "another name.",
            )
        table = f"{app.name}_{subject_type}"
        # A table belongs to the app with the longest name that starts it.
        for other in self.app_names:
            if len(other) > len(app.name) and table.startswith(f"{other}_"):
                yield (
                    key,
                    f"The record '{record.name}' makes the table "
                    f"'{table}', and each table that starts with "
                    f"'{other}_' belongs to the App file '{other}'. "
                    "Give this record another name.",
                )
        if table in self.python_tables:
            yield (
                key,
                f"The record '{record.name}' makes the table '{table}', and Druks or a "
                "Python app has a table with that name. Give this record another name.",
            )
        # A row of a listed record names the row that lists it in ``_<record>_id``.
        for name in (table, f"_{subject_type}_id"):
            if len(name) > constants.LONGEST_NAME:
                yield (
                    key,
                    f"The record '{record.name}' makes the name '{name}' in the database, "
                    f"and Postgres keeps only {constants.LONGEST_NAME} characters of a name. Give "
                    "the record a shorter name.",
                )
        if subject_type in RESERVED_SEGMENTS:
            yield (
                key,
                f"A record cannot take the name '{record.name}'. Druks keeps that "
                "name for its own routes of each app. Give the record another name.",
            )
        if record.name in self.secret_fields:
            yield (
                key,
                f"A record cannot take the name '{record.name}'. It is the name of a "
                "service. Give the record another name.",
            )

    def check_field(self, record, field, key, records):
        """Check one field of ``record``: its type, its sign-in, its key and its list."""
        yield from self.check_type(field, key, records)
        if field.is_status:
            if field.is_counted:
                yield (
                    f"{key}.status",
                    "A counted field holds a number. Put 'status' on a text field.",
                )
            elif field.many:
                yield f"{key}.status", "A status holds one text. Remove 'many'."
            elif field.key or field.title:
                yield (
                    f"{key}.status",
                    "A key or title names the row. Put 'status' on a separate text field.",
                )
            elif (field.type or "text") != "text":
                yield (
                    f"{key}.status",
                    f"'{field.name}' has type '{field.type}'. Give the status field type 'text'.",
                )
        if field.is_image and field.type != "file":
            yield (
                f"{key}.image",
                f"'{field.name}' holds no file. Put 'image' on a field of type 'file'.",
            )
        is_always_shown = (
            field.key or field.title or field.is_status or field.is_image or field.editable
        )
        if field.is_hidden and (is_always_shown or (field.many and field.type in records)):
            yield (
                f"{key}.hidden",
                "Druks always shows a key, a title, a status, a picture, an editable field and a "
                "list of rows. Remove 'hidden'.",
            )
        if field.title and (field.many or field.type not in ("text", "slug", "repository")):
            yield (
                f"{key}.title",
                "A title names one row. Give it a single text, slug or repository.",
            )
        if field.covers:
            types = {each.name: each.type or "text" for each in record.stored_fields}

            for name in field.covers:
                covered_type = types.get(name)

                if covered_type in ("user", "guest"):
                    yield (
                        f"{key}.of",
                        f"An approval cannot cover the {covered_type} field '{name}'. "
                        "Remove it from 'of'.",
                    )
                elif (
                    covered_type not in constants.COVERABLE_TYPES
                    and covered_type not in self.granted_account_services
                ):
                    yield (
                        f"{key}.of",
                        f"'{name}' is no plain field of '{record.name}'. "
                        "Name a plain field or a file of that record.",
                    )
        if field.preview:
            service = self.granted_account_services.get(field.type)
            inputs = service.preview_inputs if service else {}
            stored = {each.name: each for each in record.stored_fields}

            if not inputs:
                yield (
                    f"{key}.preview",
                    f"The shell has no drawing of what '{field.name}' holds. Put 'preview' "
                    "on a field that holds accounts of a service with a drawing, or remove it.",
                )
            for part, names in field.preview.items():
                types = inputs.get(part, ())

                if inputs and not types:
                    yield (
                        f"{key}.preview.{part}",
                        f"The drawing of '{field.type}' takes {', '.join(inputs)}. "
                        f"Remove '{part}'.",
                    )
                for name in names if types else []:
                    named = stored.get(name)

                    if not named or named.many or (named.type or "text") not in types:
                        yield (
                            f"{key}.preview.{part}",
                            f"'{name}' is no {' or '.join(types)} field of '{record.name}'. "
                            "Name a single field of that type.",
                        )
        if not field.is_counted and len(field.name) > constants.LONGEST_NAME:
            yield (
                f"{key}.name",
                f"The field '{field.name}' makes a column of that name, and Postgres keeps "
                f"only {constants.LONGEST_NAME} characters of a name. Give the field a shorter "
                "name.",
            )
        if field.many and field.type in records:
            first = next(each for each in record.fields if each.many and each.type == field.type)
            if first is not field:
                yield (
                    key,
                    f"The fields '{first.name}' and '{field.name}' both list the record "
                    f"'{field.type}'. A listed row names only the row that lists it, so "
                    "the two fields would hold the same rows. Keep one of the two, or "
                    "list another record.",
                )
        if field.many and field.type in records and spec.holds_a_sign_in(record, records):
            yield (
                key,
                f"The field '{field.name}' lists the record '{field.type}', and the "
                f"key of '{record.name}' is a sign-in. A listed row would belong to "
                "the person who signed in, and only the row with the sign-in names "
                f"that person. Remove 'many', or give '{field.type}' a sign-in key of "
                "its own.",
            )
        if field.type in self.sign_in_services and not field.key:
            yield (
                key,
                f"The field '{field.name}' is typed with the service '{field.type}' "
                "and is no key. A row with a sign-in belongs to the person who signed "
                "in, so the sign-in names the row. Make it the key of "
                f"'{record.name}', or move it to a record of its own.",
            )
        if field.key and field.type in records:
            yield (
                key,
                f"The key '{field.name}' has the record '{field.type}' as its "
                "type. A key is a value of the row itself, not a link to another "
                "row. Give the key a type such as 'slug' or 'text'.",
            )
        if field.many and field.type == record.name:
            yield (
                key,
                f"The field '{field.name}' lists the record '{record.name}' that "
                "holds it. A row cannot belong to a row of its own record. List "
                "another record.",
            )

    def check_saves(self, record, place, records, owners):
        """Check the ``saves`` of ``record``: each event finds one row by the key, and
        the row belongs to no person. A watcher that always polls sign-ins needs
        one ``user`` field for the person who signed in.
        With ``saves.in``, the event also names one owner row, by its key or by a
        ``text`` field that ``lookup`` names."""
        saves = record.saves
        owners_by_list = {
            f"{owner}.{field}": records[owner]
            for owner, field in owners.get(record.name, {}).items()
        }
        owner = owners_by_list.get(saves.list_name)
        owner_key = None
        if owner:
            owner_key = owner.key_field
            if not owner_key:
                yield (
                    f"{place}.in",
                    f"The record '{owner.name}' has no key. Give '{owner.name}' a field with "
                    "'key: true' so the event can name one row.",
                )
        elif owners_by_list and saves.list_name:
            yield (
                f"{place}.in",
                f"'{saves.list_name}' does not list '{record.name}'. "
                f"Use 'in: {next(iter(owners_by_list))}'.",
            )
        elif owners_by_list:
            yield (
                place,
                f"The record '{record.name}' has 'saves' without 'in'. "
                f"Use 'in: {next(iter(owners_by_list))}' to name the list that takes the row.",
            )
        elif saves.list_name:
            yield f"{place}.in", f"No 'many' field lists '{record.name}'. Remove 'in'."

        yield from self.check_events(saves.on_event, f"{place}.onEvent")
        key = record.key_field
        if not key:
            yield (
                place,
                f"The record '{record.name}' has 'saves' and no key. Druks finds the "
                "row of an event by its key, to update the row or to add it. Give "
                f"'{record.name}' a field with 'key: true'.",
            )
        else:
            if key.editable:
                yield (
                    place,
                    f"The record '{record.name}' has 'saves', and a person edits its key "
                    f"'{key.name}'. The next event with the old key then adds a second "
                    f"row. Remove 'editable' from '{key.name}'.",
                )
            users = [field.name for field in record.fields if field.type == "user"]
            fields = record.fields_by_name

            for name, save in saves.on_event.items():
                watcher = self.sign_in_events.get(name)
                if watcher and not users:
                    yield (
                        f"{place}.onEvent.{name}",
                        f"The record '{record.name}' has 'saves' on '{name}', the event "
                        f"of the watcher '{watcher.name}' on each sign-in to "
                        f"'{watcher.watches}', and no field typed 'user'. Druks writes the "
                        "person who signed in to such a field. Add a field typed 'user' "
                        f"to '{record.name}', or remove the event from 'saves'.",
                    )
                elif watcher and len(users) > 1:
                    yield (
                        f"{place}.onEvent.{name}",
                        f"The record '{record.name}' has 'saves' on '{name}', the event "
                        f"of the watcher '{watcher.name}' on each sign-in to "
                        f"'{watcher.watches}', and {len(users)} fields typed 'user': "
                        f"{', '.join(users)}. Druks writes the person who signed in to one "
                        "field, and it cannot tell which. Keep one field typed 'user', or "
                        "remove the event from 'saves'.",
                    )
                if name not in self.events:
                    continue
                event_fields = self.events[name]
                event_key = f"{place}.onEvent.{name}"

                for field_name in save.fields:
                    if field_name not in fields:
                        yield (
                            f"{event_key}.fields",
                            f"The record '{record.name}' has no field '{field_name}'. "
                            "Name a field of the record.",
                        )
                    elif fields[field_name].type == "approval":
                        yield (
                            f"{event_key}.fields.{field_name}",
                            f"An event cannot write the approval '{field_name}'. "
                            "Remove the mapping.",
                        )
                    elif fields[field_name].is_counted:
                        yield from check_stored_field(
                            record, records, field_name, f"{event_key}.fields.{field_name}"
                        )
                    elif not fields[field_name].takes_event_value(records):
                        yield (
                            f"{event_key}.fields.{field_name}",
                            f"An event cannot write the field '{field_name}' of type "
                            f"'{fields[field_name].type}'. Remove the line from 'fields'.",
                        )
                owner_lookup = owner_key and f"{owner.name}.{owner_key.name}"
                if save.lookup and not saves.list_name:
                    yield f"{event_key}.lookup", "'lookup' needs 'saves.in'. Remove 'lookup'."
                elif owner_lookup and save.lookup:
                    [lookup] = save.lookup
                    owner_name, _, field_name = lookup.partition(".")
                    owner_fields = owner.fields_by_name
                    field = owner_fields.get(field_name) if owner_name == owner.name else None
                    if not field:
                        yield (
                            f"{event_key}.lookup",
                            f"'lookup' names '{lookup}', and that is no field of "
                            f"'{owner.name}'. Name a field as '{owner.name}.<field>', such as "
                            f"'{owner_lookup}'.",
                        )
                    elif not field.key and ((field.type or "text") != "text" or field.many):
                        yield (
                            f"{event_key}.lookup",
                            f"'lookup' names '{lookup}', and '{field_name}' is no key and no "
                            "'text' field without 'many'. Druks finds the owner row by one "
                            f"of them. Use '{owner_lookup}' or such a field in 'lookup'.",
                        )
                elif owner_key and not save.lookup and owner_key.name not in event_fields:
                    yield (
                        event_key,
                        f"The event '{name}' has no field '{owner_key.name}'. Use 'lookup' "
                        f"to give the key '{owner.name}.{owner_key.name}' of the owner row.",
                    )
                if key.name not in save.fields and key.type == "agent":
                    yield (
                        event_key,
                        f"The key '{key.name}' has the type 'agent', and an event gives an "
                        "agent only through a line of 'fields'. Give the key a line in "
                        "'fields'.",
                    )
                elif key.name not in save.fields and key.name not in event_fields:
                    yield (
                        event_key,
                        f"The event '{name}' has no field with the name of the key of "
                        f"the record '{record.name}', so it finds no row to save. "
                        f"Give '{key.name}' a template in 'fields'.",
                    )
        if spec.holds_a_sign_in(record, records):
            yield (
                place,
                f"The record '{record.name}' has 'saves', and its rows hold a sign-in. "
                "A row with a sign-in belongs to the person who signed in, and an event "
                "cannot give it that person yet. Remove 'saves', or remove the field "
                "typed with a service.",
            )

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

    def check_finished(self, workflow, place, record, records, named):
        """A run that starts after another one works on the row of that one. ``named``
        holds the workflows of the App file by name."""
        for name in workflow.runs.on_workflow_finished:
            finished = named.get(name)
            # A name of a workflow of the file means that workflow, and else a
            # Workflow file, which has no record.
            finished_record = finished.record if finished else None
            if record and (finished or name in self.workflows) and finished_record != record.name:
                other = f"'{finished_record}'" if finished_record else "no record"
                yield (
                    f"{place}runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' works on '{record.name}' and runs "
                    f"after '{name}', which works on {other}. Druks cannot tell which "
                    f"'{record.name}' the new run works on. Name a workflow on "
                    f"'{record.name}', or remove the record of '{workflow.name}'.",
                )
            holder = records.get(finished_record)
            if not record and holder and spec.holds_a_sign_in(holder, records):
                yield (
                    f"{place}runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' has no record and runs after "
                    f"'{name}', whose rows of '{finished.record}' hold a sign-in. A run "
                    "with no record shows to each person who can use the app, and it "
                    "would get the values of the run of the person who signed in. Give "
                    f"'{workflow.name}' the record '{finished.record}', or remove '{name}' "
                    "from 'onWorkflowFinished'.",
                )
            followed = finished or self.workflows.get(name)
            if (
                not record
                and followed
                and self.get_sign_in_events(followed).keys() & followed.runs.on_event
            ):
                yield (
                    f"{place}runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' runs after '{name}', and each run of "
                    f"'{name}' is on the sign-in of a person. A run of '{workflow.name}' "
                    "shows to more people, and it would get the values of the run of the "
                    f"person who signed in. Remove '{name}' from 'onWorkflowFinished', and "
                    f"do the work in a step of '{name}'.",
                )

    def check_events_of_people(self, workflow, place, record, records):
        """A run on a sign-in is the run of the person who signed in, and each other run
        of an App file shows to each person who can use the app. A workflow with no
        record takes the event of a watcher on a sign-in. Each run of it is on the sign-in
        of the event, which its one input typed with the service holds, and nothing else
        starts it."""
        sign_in_events = self.get_sign_in_events(workflow)
        taken = [name for name in workflow.runs.on_event if name in sign_in_events]
        services = sorted({sign_in_events[name].watches for name in taken})
        events = f"{', '.join(taken)}, of a watcher on each sign-in to {', '.join(services)}"
        if record and taken:
            yield (
                f"{place}runs.onEvent",
                f"The workflow '{workflow.name}' runs 'onEvent' on {events}, and it has the "
                f"record '{record.name}'. A run on such an event is a run on the sign-in. "
                f"Remove 'record' from '{workflow.name}', and give it one input typed with "
                f"'{services[0]}'.",
            )
        elif taken:
            holders = [entry.name for entry in workflow.inputs if entry.type in services]
            if len(services) > 1 or len(holders) != 1:
                yield (
                    f"{place}runs.onEvent",
                    f"The workflow '{workflow.name}' runs 'onEvent' on {events}, and it has "
                    f"{len(holders)} inputs typed with such a service. A run on such an "
                    "event is a run on the sign-in. Take the events of watchers on one "
                    f"service, and give '{workflow.name}' one input typed with that service, "
                    "which holds the sign-in.",
                )
            others = [
                *(["onDemand"] if workflow.runs.on_demand else []),
                *(["onSchedule"] if workflow.runs.on_schedule else []),
                *(["onWorkflowFinished"] if workflow.runs.on_workflow_finished else []),
                *(f"onEvent.{name}" for name in workflow.runs.on_event if name not in taken),
            ]
            if others:
                yield (
                    f"{place}runs",
                    f"The workflow '{workflow.name}' runs 'onEvent' on {events}, so each "
                    "run of it is on a sign-in, and only such an event gives one. Remove "
                    f"{', '.join(others)}, or move them to another workflow.",
                )
        if not record and workflow.runs.on_event:
            for index, entry in enumerate(workflow.inputs):
                if entry.type in self.sign_in_services and entry.type not in services:
                    yield (
                        f"{place}inputs.{index}.type",
                        f"The workflow '{workflow.name}' runs 'onEvent', and its input "
                        f"'{entry.name}' is typed with the service '{entry.type}'. Only "
                        f"the event of a watcher on a sign-in to '{entry.type}' gives a "
                        "sign-in. Take the event of such a watcher, or remove the input.",
                    )
        # The event of a watcher on a sign-in takes the refusal above.
        if list_sign_ins(record, records) and len(taken) < len(workflow.runs.on_event):
            yield (
                f"{place}runs.onEvent",
                f"The workflow '{workflow.name}' runs 'onEvent', and the rows of "
                f"'{record.name}' hold a sign-in. An event starts its runs as the person of "
                "the delivery or the default account, and a run on a sign-in must be the "
                "run of the person who signed in. Remove 'onEvent', or use another record.",
            )

    def check_add_forms(self, app, records):
        """The add form of a record holds the inputs of each workflow that runs
        ``onRecordAdd`` on it, so an input has one type in all of them."""
        types = {}
        for number, workflow in enumerate(app.workflows):
            place = f"workflows.{number}."
            record = records.get(workflow.record)
            if workflow.runs.on_record_add and record:
                fields = {field.name: field.type for field in record.fields}
                for index, entry in enumerate(workflow.inputs):
                    # An input named like a field takes the type of the field.
                    declared = fields.get(entry.name, entry.type)
                    if declared:
                        first = types.setdefault((record.name, entry.name), declared)
                        if first != declared:
                            yield (
                                f"{place}inputs.{index}",
                                f"The add form of '{record.name}' has the input "
                                f"'{entry.name}' twice, with the types '{first}' and "
                                f"'{declared}'. Give the input one type in each workflow "
                                "that runs 'onRecordAdd'.",
                            )

    def check_keyless_lists(self, app, records):
        """A listed record with no key loses its rows to each answer, and a listed record
        that nothing writes stays empty."""
        subjects = app.subjects
        answers = {
            (workflow.record, output.name)
            for workflow in app.workflows
            for step in workflow.steps
            for output in self.list_answers(step, app.instructions)
        }
        keyless = [
            (f"records.{number}.fields.{index}", record, field, records[field.type])
            for number, record in enumerate(app.records)
            for index, field in enumerate(record.fields)
            if field.many and field.type in records and not records[field.type].key_field
        ]
        for key, record, field, listed in keyless:
            loss = (
                f"The record '{listed.name}' has no key, so an answer named "
                f"'{field.name}' replaces all its rows."
            )
            fix = f"Give '{listed.name}' a field with 'key: true'."
            if (record.name, field.name) in answers:
                if listed.name in subjects:
                    yield (
                        key,
                        f"{loss} A workflow works on '{listed.name}', so a person adds "
                        f"rows that the answer deletes. {fix}",
                    )
                for each in listed.fields:
                    if each.editable:
                        yield (
                            key,
                            f"{loss} A person edits the field '{each.name}', and the "
                            f"answer deletes the edit. {fix}",
                        )
            elif listed.name not in subjects and not listed.saves:
                yield (
                    key,
                    f"Nothing writes the record '{listed.name}'. No workflow works on "
                    f"it, and no step of a workflow on '{record.name}' gives an output "
                    f"named '{field.name}'. Add that output to a step, or remove the "
                    "field.",
                )

    def check_instructions(self, instructions, workflows, records):
        """Check each instruction once, against the steps of ``workflows`` that use it.
        Its prompt and each ``value`` of its outputs read what those steps have, and
        those workflows give the type of an output with only a name. Nothing gives a
        type to an output of an instruction that no step uses."""
        by_name = {instruction.name: instruction for instruction in instructions}
        for number, instruction in enumerate(instructions):
            key = f"instructions.{number}"
            users = [
                workflow
                for workflow in workflows
                if any(step.instruction == instruction.name for step in workflow.steps)
            ]
            if not users:
                yield from self.check_documents(instruction, f"{key}.outputs", [])
                for index, output in enumerate(instruction.outputs):
                    if not output.is_typed:
                        yield (
                            f"{key}.outputs.{index}",
                            f"The output '{output.name}' has only a name, and no step "
                            f"uses the instruction '{instruction.name}', so nothing gives "
                            "its type. Give the output a 'type'.",
                        )
                    elif output.writes:
                        yield from self.check_writes(
                            output, f"{key}.outputs.{index}.writes", output, records
                        )
                continue
            # A workflow on an unknown record takes its own refusal, and gives no type.
            placed_workflows = [
                workflow for workflow in users if not workflow.record or workflow.record in records
            ]
            if not placed_workflows:
                continue
            givers = [
                spec.list_typed_values(workflow, records, by_name, self.steps, self.workflows)
                for workflow in placed_workflows
            ]
            # The record and the values of each step that uses the instruction.
            uses = [
                (records.get(workflow.record), values)
                for workflow in placed_workflows
                for step, values in zip(
                    workflow.steps, self.list_values(workflow, instructions), strict=False
                )
                if step.instruction == instruction.name
            ]
            # The check refuses givers that differ below, so the first one counts here.
            yield from self.check_documents(
                instruction, f"{key}.outputs", [giver for each in givers for giver in each]
            )
            if instruction.prompt:
                yield from check_template(instruction.prompt, f"{key}.prompt", records, uses)
            # A ``value`` also reads the outputs that the agent answers, because Druks
            # fills it after the answer.
            answered = {output.name for output in instruction.outputs if not output.value}
            for index, output in enumerate(instruction.outputs):
                found = [spec.find_declaration(output, each) for each in givers]
                declarations = [declaration for declaration in found if declaration]
                if output.value:
                    yield from check_output_value(
                        output,
                        f"{key}.outputs.{index}.value",
                        # The check refuses givers that differ below, so the first one counts.
                        declarations[0] if declarations else None,
                        records,
                        [(record, values | answered) for record, values in uses],
                    )
                yield from self.check_value(output, f"{key}.outputs.{index}", records)
                if len(declarations) < len(found):
                    yield (
                        f"{key}.outputs.{index}",
                        f"The output '{output.name}' has only a name, and no field of the "
                        "record and no output of a step or an instruction has that name. "
                        "Give the output a 'type'.",
                    )
                # What the loader reads to make the type of a value.
                shapes = {
                    declaration.model_dump_json(
                        include={
                            "type",
                            "many",
                            "choices",
                            "max_length",
                            "max_items",
                            "minimum",
                            "maximum",
                            "fields",
                        },
                        exclude_defaults=True,
                    )
                    for declaration in declarations
                }
                if len(shapes) > 1:
                    yield (
                        f"instructions.{number}.outputs.{index}",
                        f"The output '{output.name}' has only a name, and the workflows "
                        f"that use the instruction '{instruction.name}' do not give it "
                        "one type. Give the output a 'type'.",
                    )
                if output.writes and declarations:
                    yield from self.check_writes(
                        output, f"{key}.outputs.{index}.writes", declarations[0], records
                    )

    def check_writes(self, output, key, declaration, records):
        """Check the fields that ``writes`` of ``output`` names. ``declaration`` gives
        the type of the output."""
        listed = records.get(declaration.type) if declaration.many else None
        if output.value:
            yield (
                key,
                f"The output '{output.name}' has 'writes' and 'value'. 'writes' names the "
                "fields that the agent gives, and Druks fills a 'value' with no agent. "
                "Remove 'writes'.",
            )
        elif listed and listed.key_field:
            fields = listed.fields_by_name
            for name in output.writes:
                field = fields.get(name)
                if not field:
                    yield (
                        key,
                        f"'writes' names '{name}', and the record '{listed.name}' has no "
                        f"field with that name. Name a field of '{listed.name}'.",
                    )
                elif field.key:
                    yield (
                        key,
                        f"'writes' names '{name}', the key of '{listed.name}'. The agent "
                        f"gives the key of each row. Remove '{name}' from 'writes'.",
                    )
                elif field.type == "approval":
                    yield (
                        key,
                        f"'writes' names '{name}', an approval. A step cannot write an "
                        f"approval. Remove '{name}' from 'writes'.",
                    )
                else:
                    yield from check_stored_field(listed, records, name, key, is_write=True)
        else:
            yield (
                key,
                f"The output '{output.name}' has 'writes', and it is no 'many' output of "
                "a record with a key. Druks finds each row that the agent writes by its "
                "key. Remove 'writes'.",
            )

    def list_answers(self, step, instructions):
        """The outputs that a step gives: its own, those of its instruction and those
        of its Step file or its Workflow file."""
        answers = list(step.outputs)
        for instruction in instructions:
            if instruction.name == step.instruction:
                answers += instruction.outputs
        used = self.steps.get(step.uses) or self.workflows.get(step.uses)
        if used:
            answers += used.outputs
        return answers

    def check_documents(self, instruction, key, givers):
        """One call of an instruction keeps one document, so an instruction has at most
        one ``markdown`` output. ``givers`` give the type of an output with only a name."""
        documents = [
            output.name
            for output in instruction.outputs
            if (spec.find_declaration(output, givers) or output).type == "markdown"
        ]
        if len(documents) > 1:
            names = " and ".join(f"'{name}'" for name in documents)
            yield (
                key,
                f"The instruction '{instruction.name}' has {len(documents)} 'markdown' "
                f"outputs: {names}. One call keeps one document. Give the others the type "
                "'text'.",
            )

    def list_values(self, workflow, instructions):
        """The names under ``workflow`` that each step of ``workflow`` can read: the facts
        of the run, the inputs, ``note`` in a workflow with ``requestChanges``, and what
        the steps before it give. The last set holds what the workflow has after its last
        step."""
        values = constants.FACTS | {entry.name for entry in workflow.inputs}
        if workflow.can_request_changes:
            values.add("note")
        reads = [set(values)]
        for step in workflow.steps:
            values |= {output.name for output in self.list_answers(step, instructions)}
            if step.ask:
                values.add("answers")
            reads.append(set(values))
        return reads

    def check_workflow_file(self, workflow):
        """Check one Workflow file, which belongs to no app and has no record."""
        yield from self.check_workflow(
            workflow,
            place="",
            record=None,
            records={},
            instructions=workflow.instructions,
            named={},
            kind=workflow.name,
        )
        yield from self.check_no_file(
            [
                *((f"inputs.{index}", entry) for index, entry in enumerate(workflow.inputs)),
                *((f"outputs.{index}", entry) for index, entry in enumerate(workflow.outputs)),
                *(
                    (f"steps.{number}.outputs.{index}", output)
                    for number, step in enumerate(workflow.steps)
                    for index, output in enumerate(step.outputs)
                ),
                *(
                    (f"instructions.{number}.outputs.{index}", output)
                    for number, instruction in enumerate(workflow.instructions)
                    for index, output in enumerate(instruction.outputs)
                ),
            ],
            "a Workflow file",
        )
        yield from self.check_finished(workflow, place="", record=None, records={}, named={})
        yield from self.check_events_of_people(workflow, place="", record=None, records={})
        yield from self.check_instructions(workflow.instructions, [workflow], {})

    def check_workflow(self, workflow, place, record, records, instructions, named, kind):
        """Check what a workflow of an App file and a Workflow file share. ``named``
        holds each workflow that ``onWorkflowFinished`` can name beside a Workflow file,
        and ``kind`` is the kind of the workflow."""
        fields = record.fields_by_name if record else {}
        sign_ins = list_sign_ins(record, records)
        if not record and self.get_sign_in_events(workflow).keys() & workflow.runs.on_event:
            # A workflow on a sign-in holds it in its input typed with the service.
            sign_ins = {
                entry.name: entry.type
                for entry in workflow.inputs
                if entry.type in self.sign_in_services
            }
        givers = spec.list_typed_values(
            workflow,
            records,
            {instruction.name: instruction for instruction in instructions},
            self.steps,
            self.workflows,
        )
        yield from self.check_inputs(workflow, place, fields, records)
        yield from self.check_unfilled(workflow, place, record, records)
        yield from self.check_runs(workflow, place, record, records, fields, named, kind)
        yield from self.check_steps(
            workflow, place, record, records, instructions, givers, sign_ins
        )
        yield from self.check_outputs(
            workflow, place, records, fields, instructions, givers, sign_ins
        )

    def check_inputs(self, workflow, place, fields, records):
        """Check each input by itself. ``fields`` holds the fields of the record by name,
        and an input named like a field is that field."""
        for index, entry in enumerate(workflow.inputs):
            yield from check_stored_field(
                records.get(workflow.record), records, entry.name, f"{place}inputs.{index}"
            )
            yield from self.check_value(entry, f"{place}inputs.{index}", records)
            yield from self.check_sign_in_input(entry, f"{place}inputs.{index}")
            if entry.name in fields and fields[entry.name].type in ("approval", "guest"):
                kind = "a guest" if fields[entry.name].type == "guest" else "an approval"
                yield (
                    f"{place}inputs.{index}",
                    f"The input '{entry.name}' names {kind} field. Remove the input.",
                )
            elif not spec.find_declaration(entry, list(fields.values())):
                yield (
                    f"{place}inputs.{index}",
                    f"The input '{entry.name}' has only a name, and the workflow has no "
                    "field of a record with that name. Give the input a 'type'.",
                )
            # An entry with only choices is a text.
            elif (
                entry.is_typed
                and entry.name in fields
                and (entry.type or "text", entry.many)
                != (fields[entry.name].type or "text", fields[entry.name].many)
            ):
                yield (
                    f"{place}inputs.{index}",
                    f"The input '{entry.name}' has the name of a field of the record, and "
                    "its 'type' or its 'many' is not that of the field. The workflow writes "
                    "the input to the field. Remove the 'type' of the input, or give the input "
                    "another name.",
                )
            else:
                # The add writes the default of an input named like a field to the field.
                yield from self.check_default(
                    entry, fields.get(entry.name, entry), f"{place}inputs.{index}", records
                )

    def check_unfilled(self, workflow, place, record, records):
        """A start fills an input from the names that it gives, and the row fills an input
        named like a field. Refuse each required input and each need that a start of the
        workflow cannot fill, because that start then never runs the workflow."""
        runs = workflow.runs
        fields = {field.name for field in record.fields} if record else set()
        no_field = f", which is no field of '{record.name}'" if record else ""
        the_workflow = f"The workflow '{workflow.name}'"
        required_inputs = [
            (f"{place}inputs.{index}", entry)
            for index, entry in enumerate(workflow.inputs)
            if entry.is_required and entry.name not in fields
        ]
        # A need reads its first name, and only an input that is no field can be empty.
        unfilled_inputs = {entry.name for entry in workflow.inputs} - fields
        input_needs = [
            (need, need.split(".")[0])
            for need in workflow.needs
            if need.split(".")[0] in unfilled_inputs
        ]
        # The add form gives each input but rows.
        rows = {
            entry.name
            for _, entry in required_inputs
            if runs.on_record_add and entry.many and entry.type in records
        }
        for key, entry in required_inputs:
            if entry.name in rows:
                yield (
                    key,
                    f"{the_workflow} runs 'onRecordAdd' and requires the input "
                    f"'{entry.name}', which holds rows of '{entry.type}'. The add takes no "
                    "rows, so no add can start the workflow. Make the input optional, or "
                    "remove 'onRecordAdd'.",
                )
        # A change, a tick and a start at a time give no inputs. Such a start takes the
        # refusal alone, so that an input or a need is one line.
        schedule = runs.on_schedule
        word, start = "", ""
        if runs.on_record_change:
            word, start = "onRecordChange", "change"
        elif schedule and is_cron(schedule):
            word, start = "onSchedule", "tick"
        elif record and any(
            field.name == schedule and field.type == "time" for field in record.fields
        ):
            word, start = "onSchedule", "start at the time"
        if word:
            for key, entry in required_inputs:
                if entry.name not in rows:
                    yield (
                        key,
                        f"{the_workflow} runs '{word}' and requires the input "
                        f"'{entry.name}'{no_field}. A {start} gives no inputs, so no {start} "
                        "can start the workflow. Make the input optional, or remove "
                        f"'{word}'.",
                    )
            for need, first in input_needs:
                yield (
                    f"{place}needs",
                    f"{the_workflow} runs '{word}' and needs '{need}' from the input "
                    f"'{first}'{no_field}. A {start} gives no inputs, so the need is always "
                    f"empty, and no {start} starts the workflow. Need a field of the "
                    "record, or remove the need.",
                )
            return
        # The same event can start the workflow twice. Only the direct start takes
        # the templates of ``runs.onEvent``: None says that a start takes no ``inputs``.
        on_event = [
            (f"runs 'onEvent' on '{event}'", f"remove '{event}' from 'onEvent'", event, run.inputs)
            for event, run in runs.on_event.items()
            if event in self.events
        ]
        saved_starts = []
        if runs.on_record_add and record.saves:
            saved_starts = [
                (
                    f"runs 'onRecordAdd' on '{record.name}', which the event '{event}' saves,",
                    f"remove '{event}' from the 'saves' of '{record.name}'",
                    event,
                    None,
                )
                for event in record.saves.on_event
                if event in self.events
            ]
        # An event gives an agent only through a line of ``inputs``, never by name.
        agent_inputs = {entry.name for entry in workflow.inputs if entry.type == "agent"}
        # The event of a watcher on a sign-in also gives the input typed with its service.
        sign_in_events = self.get_sign_in_events(workflow)
        event_values = {
            event: (self.events[event] - agent_inputs)
            | {
                entry.name
                for entry in workflow.inputs
                if event in sign_in_events and entry.type == sign_in_events[event].watches
            }
            for _, _, event, _ in [*on_event, *saved_starts]
        }
        for key, entry in required_inputs:
            if runs.on_workflow_finished:
                # This refusal covers each other start of the input.
                yield (
                    key,
                    f"{the_workflow} runs 'onWorkflowFinished' and requires the input "
                    f"'{entry.name}'{no_field}. A finished run can leave any value empty. "
                    "Make the input optional, and name it in 'needs' when the workflow "
                    "cannot run without it.",
                )
                continue
            # The refusal of the add covers an input that holds rows.
            for how, removal, event, inputs in (
                on_event if entry.name in rows else [*on_event, *saved_starts]
            ):
                if entry.name not in event_values[event] and entry.name not in (inputs or {}):
                    reason = f"The event has no field '{entry.name}'"
                    fix = "Make the input optional"
                    if entry.name in agent_inputs:
                        reason = "An event gives an agent only through a line of 'inputs'"
                        # ast-grep-ignore: rule-2
                        if inputs is not None:
                            fix = f"Give '{entry.name}' a line in the 'inputs' of the event"
                    yield (
                        key,
                        f"{the_workflow} {how} and requires the input '{entry.name}'"
                        f"{no_field}. {reason}, so no '{event}' can start the workflow. "
                        f"{fix}, or {removal}.",
                    )
        for how, _, event, inputs in [*on_event, *saved_starts]:
            for need, first in input_needs:
                if first not in event_values[event] and first not in (inputs or {}):
                    reason = f"The event has no field '{first}'"
                    fix = "Need a field of the record or of the event"
                    if first in agent_inputs:
                        reason = "An event gives an agent only through a line of 'inputs'"
                        fix = "Need a field of the record"
                        # ast-grep-ignore: rule-2
                        if inputs is not None:
                            fix = f"Give '{first}' a line in the 'inputs' of the event"
                    yield (
                        f"{place}needs",
                        f"{the_workflow} {how} and needs '{need}' from the input '{first}'"
                        f"{no_field}. {reason}, so the need is always empty, and no "
                        f"'{event}' starts the workflow. {fix}, or remove the need.",
                    )

    def check_repositories(self, workflow, place, fields):
        """A run works in one repository. A list gives it no checkout. Return whether the
        workflow has a repository."""
        # An input named like a field is that field.
        repositories = [
            f"the field '{name}'"
            for name, field in fields.items()
            if field.type == "repository" and not field.many
        ] + [
            f"the input '{entry.name}'"
            for entry in workflow.inputs
            if entry.type == "repository" and not entry.many and entry.name not in fields
        ]
        if len(repositories) > 1:
            yield (
                f"{place}inputs",
                f"The workflow '{workflow.name}' has {' and '.join(repositories)}, each of the "
                "type 'repository'. A workflow works in one repository. Keep one, and give each "
                "other one the type 'text'.",
            )
        return bool(repositories)

    def check_runs(self, workflow, place, record, records, fields, named, kind):
        """Check each start that ``runs`` names: the records, the workflows, the events
        and the schedule. A workflow whose kind is the first of the circle of starts of
        the installation takes the refusal of the circle."""
        for change in workflow.runs.on_record_change:
            name, _, field_name = change.partition(".")
            if field_name and name in records:
                yield from check_stored_field(
                    records[name], records, field_name, f"{place}runs.onRecordChange"
                )

            if name != record.name and spec.holds_a_sign_in(record, records):
                yield (
                    f"{place}runs.onRecordChange",
                    f"The workflow '{workflow.name}' runs 'onRecordChange' on '{name}', and the "
                    f"rows of '{record.name}' hold a sign-in. Any person who can use the app "
                    f"changes a '{name}', and a run on a sign-in must be the run of the person "
                    f"who signed in. Name only '{record.name}', or use another record.",
                )
            elif name not in records:
                yield (
                    f"{place}runs.onRecordChange",
                    f"'{name}' names no record of the app. Name one of its records.",
                )
            elif field_name and not has_field(records[name], [field_name], records):
                yield (
                    f"{place}runs.onRecordChange",
                    f"The record '{name}' has no field '{field_name}'. Name a field of '{name}'.",
                )
            elif field_name and name in workflow.runs.on_record_change:
                yield (
                    f"{place}runs.onRecordChange",
                    f"'{name}' includes each field of '{name}'. Remove '{name}' or '{change}'.",
                )
            # A field with an unknown type takes its own refusal, and it can be the link.
            elif (
                name != record.name
                and not any(field.type == name for field in fields.values())
                and all(
                    field.type in {None, *constants.TYPES, *records, *self.secret_fields}
                    for field in fields.values()
                )
            ):
                yield (
                    f"{place}runs.onRecordChange",
                    f"The workflow '{workflow.name}' works on '{record.name}', and "
                    f"'{record.name}' does not link to '{name}', so no change of a '{name}' "
                    f"reaches a row. Give '{record.name}' a field typed with '{name}', or "
                    f"remove '{change}' from 'onRecordChange'.",
                )
        for name in workflow.runs.on_workflow_finished:
            if name not in self.workflows and name not in named:
                yield (
                    f"{place}runs.onWorkflowFinished",
                    f"'{name}' names no workflow. Name a Workflow file, or a workflow of "
                    "this file.",
                )
        record_key = record and record.key_field
        inputs = {entry.name for entry in workflow.inputs}
        yield from self.check_events(workflow.runs.on_event, f"{place}runs.onEvent")
        sign_in_events = self.get_sign_in_events(workflow)
        for name, run in workflow.runs.on_event.items():
            if name not in self.events:
                continue
            event_key = f"{place}runs.onEvent.{name}"

            if run.actor and name not in self.webhook_events:
                yield (
                    f"{event_key}.actor",
                    "Only an event from a webhook takes 'actor'. Remove 'actor'.",
                )
            if run.subject and not record and name not in sign_in_events:
                yield (
                    f"{event_key}.subject",
                    "'subject' needs a workflow with a record, or the event of a watcher "
                    "on a sign-in. Remove 'subject'.",
                )
            elif record and name not in sign_in_events:
                if not record_key:
                    yield (
                        event_key,
                        f"The record '{record.name}' has no key. Give it a field with "
                        "'key: true' so the event can name a row.",
                    )
                elif not run.subject and record_key.name not in self.events[name]:
                    yield (
                        event_key,
                        f"The event '{name}' has no field with the name of the key of "
                        f"the record '{record.name}', so it finds no record to work "
                        f"on. Use 'subject' to give the key '{record_key.name}' of the row.",
                    )
            for entry in run.inputs:
                if entry not in inputs:
                    yield (
                        f"{event_key}.inputs",
                        f"The workflow '{workflow.name}' has no input '{entry}'. "
                        "Name an input of the workflow.",
                    )
                elif entry in fields:
                    yield (
                        f"{event_key}.inputs.{entry}",
                        f"The workflow '{workflow.name}' reads '{entry}' from the row of "
                        f"'{record.name}'. Remove the line from 'inputs'.",
                    )
        if self.circle and self.circle[0] == kind:
            # Each workflow of the circle starts the next one, and the last is the first.
            chain = ", ".join(
                f"'{first}' starts '{second}'" for first, second in pairwise(self.circle)
            )
            yield (
                f"{place}runs",
                f"These workflows start each other with no end: {chain}. Remove one "
                "of these starts from 'onRecordChange' or 'onWorkflowFinished', or one "
                "of the 'uses' steps that call a Workflow file.",
            )
        schedule = workflow.runs.on_schedule
        if schedule and not (
            is_cron(schedule) or (schedule in fields and fields[schedule].type == "time")
        ):
            yield (
                f"{place}runs.onSchedule",
                f"'{schedule}' is neither a cron nor a 'time' field of the record. Use a "
                "cron of five fields, such as '0 9 * * *', or the name of a 'time' field.",
            )
        elif schedule in fields and fields[schedule].many:
            yield (
                f"{place}runs.onSchedule",
                f"The field '{schedule}' holds more than one time, and a run starts at "
                "one time. Remove 'many' from the field, or name another 'time' field.",
            )
        elif schedule and is_cron(schedule) and not comes_due(schedule):
            yield (
                f"{place}runs.onSchedule",
                f"'{schedule}' never comes due. Write a date that exists, such as '0 9 28 2 *'.",
            )
        if workflow.runs.skip_unchanged:
            if not (schedule and is_cron(schedule)):
                yield (
                    f"{place}runs.skipUnchanged",
                    f"The workflow '{workflow.name}' has 'skipUnchanged' and no cron in "
                    "'onSchedule'. Only the tick of a cron skips a row. Add a cron to "
                    "'onSchedule', or remove 'skipUnchanged'.",
                )
            elif not (
                record
                and any(field.type in IS_UNCHANGED and not field.many for field in record.fields)
            ):
                yield (
                    f"{place}runs.skipUnchanged",
                    f"The workflow '{workflow.name}' has 'skipUnchanged', and no field of its "
                    "record tells whether a row changed. Only a field of the type "
                    f"{', '.join(repr(name) for name in IS_UNCHANGED)} does. Give the record "
                    "such a field, or remove 'skipUnchanged'.",
                )

    def check_steps(self, workflow, place, record, records, instructions, givers, sign_ins):
        """Check what the workflow needs before it starts, and each step against the
        values that it can read. ``givers`` give the type of a value with only a name."""
        named = {instruction.name: instruction for instruction in instructions}
        fields = record.fields_by_name if record else {}
        has_repository = yield from self.check_repositories(workflow, place, fields)
        declarations = {entry.name: fields.get(entry.name, entry) for entry in workflow.inputs}
        if read := workflow.agent_read:
            root, name = read
            entry = declarations.get(name) if root == "workflow" else fields.get(name)
            if not entry or entry.type != "agent" or entry.many:
                yield (
                    f"{place}agent",
                    f"The {workflow.agent_source} does not give one agent. Read an input "
                    "of the workflow or a field of its record that has the type 'agent' and "
                    "no 'many'.",
                )
        reads = self.list_values(workflow, instructions)
        # No person wrote a note before the start, so a start reads none.
        values = reads[0] - {"note"}
        for name in workflow.needs:
            yield from check_stored_field(record, records, name, f"{place}needs")
            # A start reads a name with a dot through the fields of the record.
            if name not in values and not (record and has_field(record, name.split("."), records)):
                yield (
                    f"{place}needs",
                    f"'{name}' names a value that no input and no field gives. Name an "
                    "input of the workflow or a field of its record.",
                )
        for number, step in enumerate(workflow.steps):
            key = f"{place}steps.{number}"
            values = reads[number]
            # After 'requestChanges', a step runs again with the values of each later step.
            earlier_steps = workflow.steps[:number]
            if workflow.can_request_changes:
                earlier_steps = workflow.steps
            if step.request_changes:
                above = [earlier.name for earlier in workflow.steps[:number]]
                if step.request_changes in above:
                    # The run does each step from the named one down to the question again.
                    for position in range(above.index(step.request_changes), number):
                        if workflow.steps[position].once:
                            yield (
                                f"{place}steps.{position}.once",
                                f"The step '{above[position]}' has 'once: true', and "
                                f"'requestChanges' of the step '{step.name}' runs it again. "
                                "Remove 'once: true', or name a step below it in "
                                "'requestChanges'.",
                            )
                else:
                    yield (
                        f"{key}.requestChanges",
                        f"'{step.request_changes}' names no step above '{step.name}'. Name "
                        "a step of this workflow that comes before the 'ask' step.",
                    )
            for name in step.needs:
                yield from check_read(name, f"{key}.needs", record, records, values)
            if step.when:
                yield from check_template(step.when, f"{key}.when", records, [(record, values)])
            if step.repeat:
                yield from check_template(
                    step.repeat.until, f"{key}.repeat.until", records, [(record, reads[number + 1])]
                )
            if step.fail:
                yield from check_template(step.fail, f"{key}.fail", records, [(record, values)])
            if step.announce:
                if not place:
                    yield f"{key}.announce", "Only an App file takes 'announce'. Remove 'announce'."
                elif not record:
                    yield (
                        f"{key}.announce",
                        f"The workflow '{workflow.name}' has no record, so no row shows the "
                        "sentence. Use 'announce' in a workflow with a record.",
                    )
                else:
                    template = yield from check_template(
                        step.announce, f"{key}.announce", records, [(record, reads[number + 1])]
                    )
                    if template and "workspace" in meta.find_undeclared_variables(template):
                        yield (
                            f"{key}.announce",
                            "'announce' cannot read 'workspace'. Use record, workflow or now.",
                        )
            if step.remove:
                field = fields.get(step.remove)

                if not record:
                    yield (
                        f"{key}.remove",
                        f"The workflow '{workflow.name}' has no record. Use 'remove' "
                        "in a workflow with a record.",
                    )
                elif not field or not field.many or field.type not in records:
                    yield (
                        f"{key}.remove",
                        f"'{step.remove}' names no 'many' field of '{record.name}' "
                        "that lists a record. Name a field that lists a record.",
                    )
                elif not records[field.type].key_field:
                    yield (
                        f"{key}.remove",
                        f"The record '{field.type}' has no key. Give '{field.type}' "
                        "a field with 'key: true'.",
                    )
                else:
                    yield from check_template(
                        step.where,
                        f"{key}.where",
                        records,
                        [(record, values)],
                        listed=records[field.type],
                    )
            approval_field = fields.get(step.approves)
            if approval_field and approval_field.type == "approval":
                for name in approval_field.covers:
                    if name not in step.ask:
                        yield (
                            f"{key}.ask",
                            f"The approval '{approval_field.name}' covers '{name}'. "
                            f"Add '{name}' to 'ask'.",
                        )
            elif step.approves:
                yield (
                    f"{key}.approves",
                    f"'{step.approves}' is no approval field of the record. "
                    "Name an approval field or remove 'approves'.",
                )
            for name in step.ask:
                refused = list(check_read(name, f"{key}.ask", record, records, values))
                yield from refused
                if refused or (approval_field and name in approval_field.covers):
                    continue
                declaration = spec.find_asked(name, workflow, records, givers)
                form = declaration and spec.get_asked_form(declaration, records)
                if not form:
                    yield (
                        f"{key}.ask",
                        f"'{name}' holds a value that an 'ask' step cannot show. An 'ask' "
                        "step shows a text, a markdown, a file, rows, and each item of a "
                        "'many' text as a question. Name a value of one of these types.",
                    )
                elif form == "rows":
                    # The step leaves an empty item out of its questions.
                    yield from self.check_empty_items(
                        name, f"{key}.ask", earlier_steps, "The table of an 'ask' step"
                    )
            for secret in step.secrets:
                yield from self.check_secret(secret, f"{key}.secrets")
            step_sign_ins = sign_ins
            if step.actor:
                yield from self.check_actor(step, f"{key}.actor", workflow, record, records)
                # The user gives the step a sign-in to each service that people sign in to.
                step_sign_ins = {slug: slug for slug in self.sign_in_services}
            signature = None

            if step.call:
                signature = yield from self.check_call(step, key, step_sign_ins)
            else:
                yield from self.check_access(
                    step.access, f"{key}.access", step_sign_ins, has_repository=has_repository
                )
            for name, value in step.arguments.items():
                argument_key = f"{key}.with.{name}"
                parameter = signature and signature.parameters.get(name)

                if not parameter or parameter.annotation not in (File, File | None):
                    for text_key, text in list_templates(value, argument_key):
                        yield from check_template(text, text_key, records, [(record, values)])
                    continue
                declaration = None

                # ast-grep-ignore: rule-3 -- A file gives an argument of any JSON type.
                if isinstance(value, str):
                    template = yield from check_template(
                        value, argument_key, records, [(record, values)]
                    )

                    if not template:
                        continue
                    root, path = spec.split_read(template)

                    if root == "record" and len(path) <= 2:
                        declaration = spec.find_field(record, records, path)
                    elif root == "workflow" and len(path) == 1:
                        declaration = declarations.get(path[0])
                if not declaration or declaration.type != "file":
                    yield (
                        argument_key,
                        f"{step.call} takes a file for '{name}'. Give one expression that "
                        "reads a file field, a file input or an earlier file output.",
                    )
            if step.run:
                yield from self.check_script(step.run, step.shell, f"{key}.run")
            if step.for_each and step.uses in self.workflows:
                answers = self.workflows[step.uses].list_typed_outputs(self.steps, self.workflows)
            else:
                answers = self.list_answers(step, instructions)
            for answer in answers:
                yield from check_stored_field(record, records, answer.name, key, is_write=True)
                yield from self.check_sign_in_answer(answer, key, sign_ins)
                field = fields.get(answer.name)
                if field and field.type == "approval" and (not step.run or answer.is_typed):
                    yield (
                        key,
                        f"The output '{answer.name}' names an approval field. "
                        "Only a script can empty it. Give the output only a name and print null.",
                    )
                    continue
                declaration = field or spec.find_declaration(answer, givers)
                declarations[answer.name] = declaration
                is_file = declaration and declaration.type == "file"

                if is_file and answer.value:
                    yield (
                        key,
                        f"The output '{answer.name}' is a file and has a 'value'. Remove the "
                        "'value'.",
                    )
                elif signature and not answer.value:
                    gives_file = signature.return_annotation in (File, File | None)

                    if gives_file and (not is_file or answer.source):
                        yield (
                            key,
                            f"{step.call} gives one file. Use a file output without 'from'.",
                        )
                    elif is_file and not gives_file:
                        yield (
                            key,
                            f"The output '{answer.name}' is a file, but {step.call} gives no "
                            "file. Remove the output or call a method that gives a file.",
                        )
                if field and field.editable and step.for_each:
                    yield from self.check_empty_items(
                        answer.name, key, [step], f"The edit form of the field '{answer.name}'"
                    )
                if field and step.for_each and answer.fields:
                    yield (
                        key,
                        f"The output '{answer.name}' gives a list of objects. No field holds "
                        "a list of objects. Give the output another name.",
                    )
                elif (
                    field
                    and (step.for_each or answer.type or answer.choices or answer.fields)
                    and (answer.type or "text", answer.many or bool(step.for_each))
                    != (field.type or "text", field.many)
                ):
                    fix = "Remove the 'type' of the output"
                    if step.for_each:
                        # The called file types the output, and the step makes it a list.
                        fix = "Give the field 'many: true' and the type of the output"
                    yield (
                        key,
                        f"The output '{answer.name}' has the name of a field of the record, "
                        "and its 'type' or its 'many' is not that of the field. The workflow "
                        f"writes the output to the field. {fix}, or give the output another "
                        "name.",
                    )
            for index, output in enumerate(step.outputs):
                if step.instruction and not output.value:
                    yield (
                        f"{key}.outputs.{index}",
                        f"The step calls an instruction, and nothing gives its output "
                        f"'{output.name}'. The agent answers only the outputs of the "
                        "instruction. Move the output to the instruction, or give it a "
                        "'value'.",
                    )
                if output.value:
                    yield from check_output_value(
                        output,
                        f"{key}.outputs.{index}.value",
                        spec.find_declaration(output, givers),
                        records,
                        [(record, values)],
                    )
            if step.instruction and step.instruction not in named:
                yield (
                    f"{key}.instruction",
                    f"'{step.instruction}' names no instruction of the file. Name one of "
                    "its instructions, or add the instruction.",
                )
            step_file = self.steps.get(step.uses)
            used_file = named.get(step.instruction) or step_file
            if workflow.agent and used_file and used_file.skills:
                if step_file:
                    holder, holder_key = f"the Step file '{step.uses}'", f"{key}.uses"
                else:
                    holder = f"the instruction '{step.instruction}'"
                    holder_key = f"{key}.instruction"
                agent = f"'{workflow.agent}'"
                if source := workflow.agent_source:
                    agent = f"from {source}"
                yield (
                    holder_key,
                    f"The workflow has the agent {agent}, and {holder} has "
                    "'skills'. The agent brings the skills: each step of the workflow gets "
                    f"the skills of the agent, and no other. Remove 'skills' from {holder}, "
                    "or remove 'agent' from the workflow.",
                )
            if "services" in step.model_fields_set:
                if not (step.instruction or (step_file and step_file.prompt)):
                    yield (
                        f"{key}.services",
                        "The step has 'services', and no agent answers it. Only an "
                        "'instruction' step, or a 'uses' step on a Step file with a 'prompt', "
                        "takes 'services'. Remove 'services'.",
                    )
                elif not workflow.agent:
                    yield (
                        f"{key}.services",
                        "The step has 'services', and the workflow has no 'agent'. A step "
                        "keeps services only of the agent of its workflow. Add 'agent' to the "
                        "workflow, or remove 'services'.",
                    )
            yield from self.check_uses(
                step, key, record, records, values, sign_ins, has_repository=has_repository
            )
            used = self.steps.get(step.uses) or self.workflows.get(step.uses)
            for entry in used.inputs if used else []:
                if entry.many and entry.name not in step.for_each:
                    yield from self.check_empty_items(
                        entry.name,
                        f"{key}.uses",
                        earlier_steps,
                        f"The input '{entry.name}' of the {used.kind} file '{step.uses}'",
                    )

    def check_actor(self, step, key, workflow, record, records):
        """The ``actor`` of ``step`` names a field of the record or an input of the type
        ``user``, and the run does not act as the owner of its row already."""
        holders = [*(record.fields if record else []), *workflow.inputs]
        # An input named like a field is that field.
        holder = next((entry for entry in holders if entry.name == step.actor), None)
        if not holder:
            yield (
                key,
                f"'{step.actor}' names no field of the record and no input of the workflow. "
                "Name a field or an input of the type 'user'.",
            )
        elif holder.type != "user":
            yield (
                key,
                f"'{step.actor}' has the type '{holder.type or 'text'}', and a step acts "
                f"only as a user of Druks. Give '{step.actor}' the type 'user', or name a "
                "field or an input that has it.",
            )
        if list_sign_ins(record, records):
            yield (
                key,
                f"The step has 'actor', and the key of '{record.name}' is a sign-in. A run "
                "on such a row acts as the person who signed in already. Remove 'actor', "
                "or use another record.",
            )

    def check_call(self, step, key, sign_ins):
        """Yield the refusals of the ``call`` of ``step`` and of its ``access``. A call of a
        service that people sign in to acts with one of ``sign_ins``, the sign-ins that the
        step can act with, by name, and ``access`` names what it needs of that sign-in
        alone. A call of another service acts with the client of its card, and takes no
        ``access``. A service whose card takes a key or a sign-in client is the first kind
        for a step with ``access`` or with one of ``sign_ins``, and else the second. Druks
        makes the client as ``check_client_factory`` says.
        Return the signature for the check of file arguments and outputs."""
        slug = step.call.partition(".")[0]
        get_client = self.client_factories.get(slug)
        if not get_client:
            yield (
                f"{key}.call",
                f"'{slug}' names no service with a client. Name a service of Druks whose "
                "client a step can call.",
            )
            return
        refusals = list(self.check_client_factory(slug, get_client, f"{key}.call"))
        if refusals:
            yield from refusals
            return
        signature = yield from self.check_client_call(get_client, step, f"{key}.")
        has_sign_in = slug in sign_ins.values()

        if slug in self.key_or_sign_in_services and not step.access and not has_sign_in:
            return signature
        if slug in self.sign_in_services:
            if not step.access:
                names = sorted(f"{slug}.{name}" for name in self.access_names[slug]) or [slug]
                yield (
                    f"{key}.access",
                    f"People sign in to '{slug}', and the step has no 'access'. The call acts "
                    "with a sign-in, and 'access' names what the call needs of it. Add "
                    f"'access' with one of: {', '.join(names)}.",
                )
            for entry in step.access:
                named, _, name = entry.partition(".")
                if named != slug:
                    yield (
                        f"{key}.access",
                        f"'{entry}' names the service '{named}', and the step calls '{slug}'. "
                        f"The call gets only the sign-in to '{slug}'. Name '{slug}', or "
                        "remove the entry.",
                    )
                else:
                    yield from self.check_access_name(slug, name, f"{key}.access")
            if not has_sign_in:
                yield (
                    f"{key}.call",
                    f"People sign in to '{slug}', and nothing gives the step a sign-in. The "
                    "step gets one from its 'actor', from the key of the record, or from the "
                    "input of a workflow on a sign-in. Add 'actor'.",
                )
        elif step.access:
            yield (
                f"{key}.access",
                f"People do not sign in to '{slug}', so Druks makes the call with the client "
                "of its card. Remove 'access'.",
            )
        return signature

    def check_client_call(self, get_client, caller, place, is_watcher=False):
        """Yield a refusal when the client that ``get_client`` makes names in ``calls`` no
        call that ``caller``, a step or a watcher, can make, or when its ``with`` does not
        fit the call. The class of the client is the return annotation of
        ``get_client``, so the check makes no client. A Watcher file makes a call whose
        first argument is ``position``, and a step each other call. A step gives no
        ``outputs`` to a call that the client annotates with no answer. ``place`` starts
        the key of a refusal. Return the signature of the call."""
        call = caller.call
        kind = "watcher" if is_watcher else "step"
        slug, _, name = call.partition(".")
        try:
            client = inspect.signature(get_client, eval_str=True).return_annotation
        except NameError as error:
            yield (
                f"{place}call",
                f"Druks cannot read the annotations of the get_client of '{slug}': {error}. "
                "Import each name that they use at run time, not only for type checking.",
            )
            return
        calls = []
        # A client of a library is no ServiceClient, and it names no call.
        for each in sorted(getattr(client, "calls", ())):
            # The client comes first, and then the position of a watcher call.
            first = list(inspect.signature(getattr(client, each)).parameters)[1:2]
            if (first == ["position"]) == is_watcher:
                calls.append(each)
        if name not in calls:
            yield (
                f"{place}call",
                f"The client of '{slug}' has no {kind} call '{name}'. A client names each call "
                f"that a file can make. Its {kind} calls are: {', '.join(calls) or 'none'}.",
            )
            return
        # The client, and the position of a watcher, come before the arguments of ``with``.
        # Only a step reads the annotations, for its answer and its file arguments.
        given = [None, None] if is_watcher else [None]
        try:
            signature = inspect.signature(getattr(client, name), eval_str=not is_watcher)
            signature.bind(*given, **caller.arguments)
        except NameError as error:
            yield (
                f"{place}call",
                f"Druks cannot read the annotations of {call}: {error}. "
                "Import each name that they use at run time, not only for type checking.",
            )
            return
        except TypeError as error:
            yield (
                f"{place}with",
                f"'with' does not fit {call}: {error}. Give each argument that the call "
                "requires, and no argument that it does not take.",
            )
            return
        if not is_watcher and caller.outputs and signature.return_annotation in (None, NoneType):
            yield f"{place}outputs", f"{call} gives no answer. Remove 'outputs'."
        return signature

    def check_uses(self, step, key, record, records, values, sign_ins, *, has_repository):
        """Check what a ``uses`` step names: the Step file or the Workflow file exists,
        the key of the record gives each sign-in that a Step file takes, and something
        gives each input that the file needs."""
        step_file = self.steps.get(step.uses)
        used_file = step_file or self.workflows.get(step.uses)
        if step.for_each:
            [(name, text)] = step.for_each.items()
            if step_file:
                yield (
                    f"{key}.forEach",
                    "Only a 'uses' step on a Workflow file takes 'forEach'. Remove 'forEach'.",
                )
            elif used_file and name not in {entry.name for entry in used_file.inputs}:
                yield (
                    f"{key}.forEach",
                    f"The Workflow file '{step.uses}' has no input '{name}'. Name one of "
                    "its inputs.",
                )
            yield from check_template(text, f"{key}.forEach.{name}", records, [(record, values)])
        if step_file:
            asked_services = {each.partition(".")[0] for each in step_file.access}
            if (
                Github.slug in asked_services
                and not has_repository
                and not any(entry.type == Github.slug for entry in step_file.inputs)
            ):
                yield (
                    f"{key}.uses",
                    f"The Step file '{step.uses}' needs the GitHub token of a repository. "
                    "Give the workflow a field or input of type 'repository'.",
                )
            for entry in step_file.inputs:
                if entry.type in asked_services and sign_ins.get(entry.name) != entry.type:
                    yield (
                        f"{key}.uses",
                        f"The Step file '{step.uses}' gives its box the sign-in "
                        f"'{entry.name}', and the key of the record is no '{entry.type}' "
                        f"named '{entry.name}'. A Step file gets only the sign-in that the "
                        "key of the row holds. Use it in a workflow whose record has "
                        "that key.",
                    )
        if used_file:
            for entry in used_file.inputs:
                if entry.name in step.for_each:
                    continue
                yield from check_stored_field(record, records, entry.name, f"{key}.uses")
                if (
                    entry.is_required
                    and "default" not in entry.model_fields_set
                    and not is_given(entry.name, record, records, values)
                ):
                    yield (
                        f"{key}.uses",
                        f"The {used_file.kind} file '{step.uses}' needs the input "
                        f"'{entry.name}', and no input, field or earlier output has that "
                        "name. Give the workflow an input, a field of its record or an "
                        f"output of an earlier step with the name '{entry.name}'.",
                    )
            if (
                used_file.kind == "Workflow"
                and self.get_sign_in_events(used_file).keys() & used_file.runs.on_event
            ):
                yield (
                    f"{key}.uses",
                    f"Each run of the Workflow file '{step.uses}' is on the sign-in of a "
                    "person, and only the event of a watcher gives one. Name another "
                    "Workflow file.",
                )
        elif step.uses:
            yield (
                f"{key}.uses",
                f"'{step.uses}' names no Step file and no Workflow file. Add the file, or "
                "correct the name.",
            )

    def check_outputs(self, workflow, place, records, fields, instructions, givers, sign_ins):
        """Check each output of the workflow and of its steps, and the names that the
        workflow gives its values."""
        if workflow.can_request_changes:
            # A value of the workflow hides the field of the record with its name.
            named = {
                "inputs": workflow.inputs,
                "outputs": workflow.outputs,
                "record": fields.values(),
            }
            for number, step in enumerate(workflow.steps):
                named[f"steps.{number}"] = self.list_answers(step, instructions)
            for key, entries in named.items():
                holder = "An input or an output"
                if key == "record":
                    holder = "A field of the record"
                if "note" in {entry.name for entry in entries}:
                    yield (
                        f"{place}{key}",
                        f"{holder} cannot take the name 'note' in a workflow with "
                        "'requestChanges'. Druks gives each step the value workflow.note "
                        "there. Give it another name.",
                    )
        outputs = [
            *((f"{place}outputs.{index}", output) for index, output in enumerate(workflow.outputs)),
            *(
                (f"{place}steps.{number}.outputs.{index}", output)
                for number, step in enumerate(workflow.steps)
                for index, output in enumerate(step.outputs)
            ),
        ]
        for key, output in outputs:
            yield from self.check_value(output, key, records)
            if not spec.find_declaration(output, givers):
                yield (
                    key,
                    f"The output '{output.name}' has only a name, and no field of the "
                    "record and no output of a step or an instruction has that name. "
                    "Give the output a 'type'.",
                )
        inputs = {entry.name for entry in workflow.inputs}
        for index, output in enumerate(workflow.outputs):
            declaration = spec.find_declaration(output, givers)
            if declaration and declaration.type == "guest":
                yield (
                    f"{place}outputs.{index}",
                    f"The output '{output.name}' names a guest field. Remove the output.",
                )
            yield from check_stored_field(
                records.get(workflow.record), records, output.name, f"{place}outputs.{index}"
            )
            yield from self.check_sign_in_answer(output, f"{place}outputs.{index}", sign_ins)
            # The caller gives the input of ``forEach`` in a template, and not by name,
            # so the list of the output takes the place of no value that the file read.
            is_item = not place and (workflow.name, output.name) in self.item_inputs
            if output.name in inputs and not is_item:
                yield (
                    f"{place}outputs.{index}.name",
                    f"The workflow has an input and an output with the name '{output.name}'. "
                    "Give the output another name.",
                )
            if not place:
                yield from self.check_empty_items(
                    output.name,
                    f"outputs.{index}",
                    workflow.steps,
                    "An output of a Workflow file",
                )
            if output.value:
                yield (
                    f"{place}outputs.{index}.value",
                    f"The output '{output.name}' of the workflow has a 'value'. Only an "
                    "output of a step takes one. Move the 'value' to an output of a step "
                    "with this name.",
                )
        values = self.list_values(workflow, instructions)[-1]
        values |= set(fields) | {output.name for output in workflow.outputs}
        for number, step in enumerate(workflow.steps):
            if step.name in values:
                yield (
                    f"{place}steps.{number}.name",
                    f"The step '{step.name}' has the name of a value of its workflow. "
                    "'needs' names values, never steps. Give the step another name.",
                )

    def check_no_file(self, entries, holder):
        """No value of ``entries``, by their keys, is a file. Druks stores each file for an
        app, and ``holder``, a Workflow file or a Step file, belongs to none."""
        for key, entry in entries:
            if entry.type == "file":
                yield (
                    f"{key}.type",
                    f"'{entry.name}' has the type 'file', and {holder} holds no file. Druks "
                    f"stores each file for an app, and {holder} belongs to none. Give "
                    f"'{entry.name}' another type, or move it to a workflow of an App file.",
                )
            yield from self.check_no_file(
                [(f"{key}.fields.{index}", field) for index, field in enumerate(entry.fields)],
                holder,
            )

    def check_step(self, step):
        values = constants.FACTS | {entry.name for entry in step.inputs}
        entries = [
            *((f"inputs.{index}", entry) for index, entry in enumerate(step.inputs)),
            *((f"outputs.{index}", entry) for index, entry in enumerate(step.outputs)),
        ]
        yield from self.check_no_file(entries, "a Step file")
        for key, entry in entries:
            yield from self.check_value(entry, key, {})
            if not entry.is_typed:
                yield (
                    key,
                    f"'{entry.name}' has only a name. Each workflow that uses a Step "
                    "file has its own record, so no field gives the type. Give it a "
                    "'type', 'choices' or 'fields'.",
                )
        for index, entry in enumerate(step.inputs):
            yield from self.check_sign_in_input(entry, f"inputs.{index}")
            if entry.is_typed:
                yield from self.check_default(entry, entry, f"inputs.{index}", {})
        for index, output in enumerate(step.outputs):
            yield from self.check_sign_in_answer(output, f"outputs.{index}", {})
            if output.value:
                yield from check_output_value(
                    output, f"outputs.{index}.value", output, {}, [(None, values)]
                )
        sign_ins = {
            entry.name: entry.type for entry in step.inputs if entry.type in self.sign_in_services
        }
        for secret in step.secrets:
            yield from self.check_secret(secret, "secrets")
        # A Step file can ask for the caller's repository. check_uses checks the caller.
        yield from self.check_access(step.access, "access", sign_ins, has_repository=True)
        if step.prompt:
            yield from check_template(step.prompt, "prompt", {}, [(None, values)])
            yield from self.check_documents(step, "outputs", [])
        if step.run:
            yield from self.check_script(step.run, step.shell, "run")

    def check_service(self, service):
        if service.name in self.python_services:
            yield (
                "name",
                f"Druks has a service with the slug '{service.name}'. A Service file "
                "cannot take it. Give the file another name.",
            )

    def check_watcher(self, watcher):
        if watcher.watches not in self.secret_fields:
            yield (
                "watches",
                f"'{watcher.watches}' names no service. Name a service of Druks or a Service file.",
            )
        elif watcher.watches in self.sign_in_services:
            # A file with no ``access`` asks as one that names only the service.
            for entry in watcher.access or [watcher.watches]:
                slug, _, name = entry.partition(".")
                if slug != watcher.watches:
                    yield (
                        "access",
                        f"'{entry}' names the service '{slug}', and the file watches "
                        f"'{watcher.watches}'. The watcher gets only the sign-in that the "
                        f"file polls. Name '{watcher.watches}', or remove the entry.",
                    )
                else:
                    yield from self.check_access_name(slug, name, "access")
        elif watcher.access:
            yield (
                "access",
                f"People do not sign in to '{watcher.watches}', and only a sign-in has "
                "'access'. Remove 'access'.",
            )
        name = watcher.emits.name
        if name in self.webhook_events:
            yield (
                "emits.name",
                f"A webhook of Druks publishes the event '{name}'. Give the event of the "
                "watcher another name.",
            )
        elif self.watchers[name] is not watcher:
            yield (
                "emits.name",
                f"The Watcher file '{self.watchers[name].name}' emits the event '{name}' too. "
                "Give the event of this watcher another name.",
            )
        if not is_cron(watcher.runs.on_schedule):
            yield (
                "runs.onSchedule",
                f"'{watcher.runs.on_schedule}' is not a cron. Write five fields, such as "
                "'*/5 * * * *'.",
            )
        elif not comes_due(watcher.runs.on_schedule):
            yield (
                "runs.onSchedule",
                f"'{watcher.runs.on_schedule}' never comes due. Write a date that exists, "
                "such as '0 9 28 2 *'.",
            )
        if watcher.run:
            yield from self.check_poll(watcher.run)
        if watcher.watches in self.secret_fields:
            yield from self.check_client(watcher)

    def check_poll(self, run):
        """Yield the refusals of ``run``, the Python of a watcher. It defines ``poll`` at its
        top level, with an ``async def`` or with an import, and it passes the lint. Druks
        calls ``poll``, so ruff counts its import as used. The check reads the code and runs
        none of it, so a package that is not installed and a ``with`` that does not fit
        ``poll`` fail at the first poll."""
        fix = "Write Python that defines async def poll(client, position)."
        try:
            statements = ast.parse(run).body
        except (SyntaxError, RecursionError, MemoryError):
            yield from self.check_script(run, "python", "run", fix)
            return
        is_defined = False
        # Ruff names an import by its module and its name.
        imports = []
        for statement in statements:
            match statement:
                case ast.AsyncFunctionDef(name="poll"):
                    is_defined = True
                case ast.FunctionDef(name="poll", lineno=line):
                    is_defined = True
                    yield (
                        "run",
                        f"Line {line} defines poll with no async, and Druks awaits poll. {fix}",
                    )
                case ast.ImportFrom(module=module, names=names):
                    imports += [
                        f"{module}.{alias.name}"
                        for alias in names
                        if (alias.asname or alias.name) == "poll"
                    ]
        if not (is_defined or imports):
            yield "run", f"The code defines no poll at its top level. {fix}"
        yield from self.check_script(run, "python", "run", fix, imports)

    def check_client(self, watcher):
        """Yield a refusal when Druks cannot make the client of the service that
        ``watcher`` watches, as ``check_client_factory`` says, or when the ``call`` of the
        file and its ``with`` do not fit the client. A ``call`` and a ``poll`` get the
        same client. The client of a Service file has no watcher call, so the check
        refuses a ``call`` on a Service file of the check, loaded or not."""
        slug = watcher.watches
        if slug in self.service_files:
            if watcher.call:
                yield (
                    "call",
                    f"The client of the Service file '{slug}' has no watcher call. Remove "
                    "'call', and in 'run' write Python that defines async def "
                    "poll(client, position).",
                )
            return
        get_client = self.client_factories.get(slug)
        if not get_client:
            yield (
                "watches",
                f"The service '{slug}' has no client, so a watcher cannot poll it. Watch "
                "another service.",
            )
            return
        refusals = list(self.check_client_factory(slug, get_client, "watches", is_watcher=True))
        if refusals:
            yield from refusals
        elif watcher.call:
            yield from self.check_client_call(get_client, watcher, "", is_watcher=True)

    def check_client_factory(self, slug, get_client, key, is_watcher=False):
        """Yield a refusal at ``key`` when Druks cannot make the client of the service
        ``slug`` with ``get_client``. Druks makes the client of a sign-in with
        ``get_client(connection)``, and the client of a card with ``get_client()``. A
        service whose card takes a key or a sign-in client makes both, with
        ``get_client(connection=None)``. A Watcher file polls with the client, and a step
        makes a call with it."""
        # Druks gives get_client the sign-in as its first argument, not by its name.
        parameters = inspect.signature(get_client).parameters
        taken = []

        for parameter in parameters.values():
            if parameter.kind == parameter.KEYWORD_ONLY:
                taken.append(f"{parameter.name} only as a keyword argument")
            else:
                taken.append(parameter.name)
        advice = "Watch another service." if is_watcher else "Call another service."

        if slug in self.key_or_sign_in_services:
            # ast-grep-ignore: rule-2 -- False and an empty string are different defaults.
            if taken != ["connection"] or parameters["connection"].default is not None:
                yield (
                    key,
                    f"Druks can use the card of '{slug}' or a sign-in. "
                    f"Define get_client(connection=None) on '{slug}'.",
                )
        elif slug in self.sign_in_services and taken != ["connection"]:
            does = "polls each sign-in" if is_watcher else "makes the call"
            yield (
                key,
                f"People sign in to '{slug}', so Druks {does} with the client that "
                f"get_client(connection) makes. The get_client of '{slug}' takes "
                f"{', '.join(taken) or 'nothing'}. {advice}",
            )
        elif slug not in self.sign_in_services and taken:
            does = "polls its card" if is_watcher else "makes the call"
            yield (
                key,
                f"People do not sign in to '{slug}', so Druks {does} with the client that "
                f"get_client() makes. The get_client of '{slug}' takes "
                f"{', '.join(taken)}. {advice}",
            )


def list_named_services(value, key):
    """What each key of ``constants.SERVICE_KEYS`` and each event gives inside ``value``, the
    dump of a manifest, up to the first dot. Not each one is a service."""
    match value:
        case str() if key in constants.SERVICE_KEYS:
            yield value.partition(".")[0]
        case dict():
            if key == "on_event":
                yield from (name.partition(".")[0] for name in value)
            for name, inner_value in value.items():
                # The arguments of a call, the maps of a ``value`` and the filter of a
                # counted field hold the data of the author. A key such as ``type`` names
                # no service there.
                if name not in ("arguments", "value", "where"):
                    yield from list_named_services(inner_value, name)
        case list():
            for inner_value in value:
                yield from list_named_services(inner_value, key)


def register_named_services(manifests: dict[Path, spec.Manifest]) -> list[str]:
    """Import each service of ``druks.services`` that a file names, with its webhooks, so
    that a file needs no table in druks.toml for it. A service that druks.toml turns off
    stays out. So does one whose slug an app or a Service file has, because the name then
    means that service. Return a refusal for each service whose library is not installed."""
    refusals = []
    slugs = {info.name for info in pkgutil.iter_modules(services.__path__) if info.ispkg}
    slugs -= {service.slug for service in registry.service_registry.declared()}
    slugs -= {part.name for part in manifests.values() if part.kind == "Service"}
    slugs -= list_disabled_services()
    for path, manifest in manifests.items():
        named = slugs.intersection(list_named_services(manifest.model_dump(), ""))
        if manifest.kind == "App":
            # A type can be a record, and a record can have the slug of a service.
            named -= {record.name for record in manifest.records}
        for slug in sorted(named):
            try:
                registry.autodiscover(f"{services.__name__}.{slug}")
            except ModuleNotFoundError as error:
                refusals.append(
                    f"{path}: The service '{slug}' needs the package '{error.name}', which is "
                    f"not installed. Install druks[{slug}]."
                )
    return refusals


def read_service_watchers(manifests: dict[Path, spec.Manifest]) -> dict[Path, spec.Watcher]:
    """Read each service's watchers unless a local file takes the name or event."""
    names = {part.name for part in manifests.values()}
    events = {part.emits.name for part in manifests.values() if part.kind == "Watcher"}
    disabled_slugs = list_disabled_services()
    watchers = {}
    for service in registry.service_registry.declared():
        if service.slug in disabled_slugs or not service.__module__.startswith("druks.services."):
            continue
        folder = Path(inspect.getfile(service)).parent / "watchers"
        for path in sorted(folder.glob("*.yaml")):
            content = yaml.load(path.read_text(), Loader=UniqueKeyLoader)
            watcher = spec.Watcher.model_validate(content)
            if watcher.name not in names and watcher.emits.name not in events:
                watchers[path] = watcher
    return watchers


def list_refusals_in_turns(texts: dict[Path, str]) -> Iterator[list[str]]:
    """The refusals of ``texts``, then those that the refused files hid, until the rest is
    right. A file with the wrong shape hides the problems of the others, because the check
    resolves the names only when each file has the right shape."""
    while True:
        try:
            check_texts(texts)
        except ManifestError as error:
            refusals = str(error).splitlines()
        else:
            return
        yield refusals
        right = leave_out_refused(texts, refusals)
        if right == texts:
            return
        texts = right


def read_declared_names(texts: dict[Path, str]) -> set[tuple[str, str]]:
    """The kind and the name that each file gives, also a file with the wrong shape. A file of
    another kind with the same name does not take its place."""
    declared = set()
    for path, text in texts.items():
        given = dict(re.findall(r"^(kind|name):[ \t]*[\"']?([\w-]+)", text, re.MULTILINE))
        if "name" in given:
            kind = "Agent" if path.suffix == ".md" else given.get("kind", "")
            declared.add((kind, given["name"]))
    return declared


def leave_out_names(refusals: list[str], declared: set[tuple[str, str]]) -> list[str]:
    return [line for line in refusals if not any(f"'{name}'" in line for _, name in declared)]


def leave_out_refused(texts: dict[Path, str], refusals: list[str]) -> dict[Path, str]:
    return {
        path: text
        for path, text in texts.items()
        if not any(refusal.startswith(f"{path}: ") for refusal in refusals)
    }


def check_change(
    texts: dict[Path, str], before: dict[Path, str], edited: Path | None = None
) -> tuple[dict[Path, spec.Manifest], list[str]]:
    """``check_texts`` for ``texts``, which take the place of ``before``. Return what each
    right file declares, and the problems that stay. Raise ``ManifestError`` only for the
    problems that ``before`` does not have, and for each problem of the file ``edited``."""
    known = set()
    kept = []
    right = texts
    for refusals in list_refusals_in_turns(texts):
        if not kept:
            first, *hidden = [*list_refusals_in_turns(before)] or [[]]
            known.update(first)
            # A later turn has no refused file, so it says that nothing has the name of that
            # file. This is a new problem when no file of ``texts`` has the name either.
            gone = read_declared_names(before) - read_declared_names(texts)
            for turn in hidden:
                known.update(leave_out_names(turn, gone))
        new = [line for line in refusals if line not in known or line.startswith(f"{edited}: ")]
        if new:
            raise ManifestError("\n".join(new))
        left_out = read_declared_names(texts) - read_declared_names(right)
        kept += leave_out_names(refusals, left_out)
        right = leave_out_refused(right, refusals)
    return check_texts(right), kept


def list_shape_refusals(
    error: pydantic.ValidationError, *, starts_with_kind: bool = True
) -> list[str]:
    """Each refusal of a file with the wrong shape: the key, then the reason. Druks reads
    an Agent file as one kind, so the places of its refusals do not start with the kind:
    ``starts_with_kind`` is false."""
    refusals = []
    for refusal in error.errors():
        # The first place of a refusal inside a file is its kind, which is not a key
        # of the file.
        places = refusal["loc"]
        if starts_with_kind:
            places = places[1:]
        key = ".".join(str(place) for place in places)
        reason = refusal["msg"]
        if refusal["type"] == "extra_forbidden":
            reason = (
                f"The format has no key '{refusal['loc'][-1]}' here. Remove the key, or "
                "correct its name."
            )
        if starts_with_kind and not refusal["loc"]:
            reason = "kind: Write App, Workflow, Step, Service or Watcher."
        refusals.append(": ".join(filter(None, [key, reason])))
    return refusals


def check_manifests(
    paths: list[Path],
    installation: Path | None = None,
    lint: bool = False,
    installed: dict[Path, str] | None = None,
) -> dict[Path, spec.Manifest]:
    """Check the given manifest files together with the files of the folder
    ``installation``, or with the texts of ``installed``, as ``check_texts`` does. A given
    file replaces an installed file with the same file name."""
    unread = {}
    given = {path.name for path in paths}
    texts = {path: text for path, text in (installed or {}).items() if path.name not in given}
    if installation:
        if not installation.is_dir():
            texts[installation], unread[installation] = "", "The folder does not exist."
        found = sorted(installation.glob("*.yaml"))
        paths = [*(path for path in found if path.name not in given), *paths]
    for path in paths:
        try:
            texts[path] = read_file(path)
        except ManifestError as error:
            texts[path], unread[path] = "", str(error)
    return check_texts(texts, unread, lint=lint)


def check_texts(
    texts: dict[Path, str], unread: dict[Path, str] | None = None, lint: bool = False
) -> dict[Path, spec.Manifest]:
    """Check the manifest files that ``texts`` holds as one installation, with the watchers
    that come with a service, and return what each one declares. ``unread`` holds the reason
    for each of them that nobody could read. The check parses every file before it raises, so
    one ``ManifestError`` holds every refusal of every file. It resolves the names and parses
    the scripts only when each file has the right shape. With ``lint``, a finding of ruff or
    shellcheck in a script is a refusal too."""
    unread = unread or {}
    refusals = []
    manifests = {}
    agents = {}
    for path, text in texts.items():
        if path in unread:
            refusals.append(f"{path}: {unread[path]}")
            continue
        try:
            manifest = parse_file(path, text)
        except ManifestError as error:
            refusals.extend(f"{path}: {line}" for line in str(error).splitlines())
            continue
        if path.suffix == ".md":
            agents[path] = manifest
        else:
            manifests[path] = manifest
    agents_by_file = {str(path): agent for path, agent in agents.items()}
    refusals.extend(
        f"{file}: {refusal}" for file, refusal in list_agents_of_two_files(agents_by_file).items()
    )
    if not refusals:
        refusals = register_named_services(manifests)
    if not refusals:
        manifests.update(read_service_watchers(manifests))
        refusals = Installation(manifests, lint=lint).list_refusals()
    if refusals:
        raise ManifestError("\n".join(refusals))
    return manifests | agents
