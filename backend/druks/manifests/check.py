import graphlib
import importlib.util
import json
import os
import pkgutil
import re
import subprocess
from itertools import pairwise
from pathlib import Path
from typing import Annotated

import jinja2
import pydantic
import yaml
from croniter import croniter
from jinja2 import meta, nodes

from druks.apps.base import RESERVED_NAMES, RESERVED_SEGMENTS
from druks.core.services import Github
from druks.models import snake_name
from druks.registry import event_fields, service_registry, webhook_registry
from druks.secrets.enums import SecretKind

from . import schemas
from .exceptions import ManifestError

MANIFEST = pydantic.TypeAdapter(
    Annotated[
        schemas.App | schemas.Workflow | schemas.Step | schemas.Service | schemas.Watcher,
        pydantic.Field(discriminator="kind"),
    ]
)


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


# What a prompt and a value read. Druks gives nothing else.
ROOTS = {"record", "workflow", "workspace"}

# Druks drops an event with one of these values for each ``onEvent``, and no file can ask
# for it: a comment of a bot, the work of a person who cannot write to the repository,
# and a pull request from a fork. An event without the field is not dropped by it.
DROPPED_EVENTS = {"author_is_bot": True, "author_can_write": False, "is_fork": True}

# Each linter reads one script on stdin. It takes no configuration file, so a script
# gets the same findings in each folder and on each machine.
RUFF = ["ruff", "check", "--isolated", "--output-format", "json", "-"]
SHELLCHECK = ["shellcheck", "--norc", "--shell", "bash", "--format", "json", "-"]


def is_cron(text: str) -> bool:
    # DBOS reads a sixth field as seconds at the start, croniter as seconds at the end.
    return len(text.split()) == 5 and croniter.is_valid(text)


def has_field(record: schemas.Record, path: list[str], records: dict[str, schemas.Record]) -> bool:
    """Whether ``path`` names a field of ``record``, through fields typed with a record."""
    for name in path:
        # The path left the records. The check does not know what a plain value holds.
        if not record:
            return True
        field = next((field for field in record.fields if field.name == name), None)
        if not field:
            return False
        record = records.get(field.type)
    return True


def is_given(name, record, records, values) -> bool:
    """Whether a name of ``needs`` or ``ask`` is a value of the run or a field of its record."""
    path = name.split(".")
    return path[0] in values or bool(record and has_field(record, path, records))


def check_template(text, key, records, uses):
    """Yield a refusal for each name that the template reads and nothing gives: a name
    other than ``record``, ``workflow`` and ``workspace``, and a ``workflow.<name>`` or
    ``record.<name>`` that no step gives. ``uses`` holds the record and the values of
    each step that fills the template. A step that lacks a value reads it as empty."""
    environment = jinja2.Environment()
    try:
        template = environment.parse(text)
    except jinja2.TemplateSyntaxError as error:
        reason = error.message.rstrip(".")
        yield key, f"Line {error.lineno} is not a template: {reason}. Correct it."
        return
    # A name that the template sets itself, such as the name of a loop, is declared.
    for name in sorted(meta.find_undeclared_variables(template) - ROOTS - set(environment.globals)):
        yield (
            key,
            f"'{name}' names nothing. A prompt or a value reads only record, workflow and "
            "workspace. Name a field as record.<name>, and an input or an earlier output as "
            "workflow.<name>.",
        )
    reads = list(template.find_all(nodes.Getattr))
    # ``record.product.profile`` holds ``record.product``. Only the whole read counts.
    held = {id(read.node) for read in reads}
    for read in reads:
        if id(read) in held:
            continue
        path = []
        root = ""
        while not root:
            match read:
                case nodes.Getattr(node=read, attr=name):
                    path.insert(0, name)
                case nodes.Name(name=root):
                    pass
                case _:
                    break
        if root not in ("workflow", "record"):
            continue
        if root == "workflow":
            given = any(path[0] in values for _, values in uses)
        else:
            given = any(record and has_field(record, path, records) for record, _ in uses)
        if not given:
            yield (
                key,
                f"'{root}.{'.'.join(path)}' names a value that no input, field or "
                "earlier output gives. Name an input or an earlier output as "
                "workflow.<name>, and a field of the record as record.<name>.",
            )


class Installation:
    """The manifests that one Druks holds together, and what a name in them can point
    to: a Step file, a Workflow file, a service with its secret fields, and an event
    with its fields."""

    def __init__(self, manifests: dict[Path, schemas.Manifest], lint: bool) -> None:
        self.manifests = manifests
        self.lint = lint
        self.steps = {
            manifest.name: manifest for manifest in manifests.values() if manifest.kind == "Step"
        }
        # Each Workflow file, with the workflows that start it.
        self.workflows = {
            manifest.name: set(manifest.runs.on_workflow_finished)
            for manifest in manifests.values()
            if manifest.kind == "Workflow"
        }
        # The loader puts the class of a Service file in the module
        # druks_manifest_<name>. The file gives its secret fields below, so a check
        # after the load does not count it as a service of Python.
        self.python_services = {
            service.slug: {name for name, field in vars(service.fields).items() if field.is_secret}
            for service in service_registry.declared()
            if not service.__module__.startswith("druks_manifest_")
        }
        # A box sends a secret to one host, and it holds no key that issues tokens.
        self.services_no_box_holds = {
            service.slug
            for service in service_registry.declared()
            if not (service.host and service.secret_kind == SecretKind.STATIC)
        }
        # A field typed with a service holds one sign-in. A box sends a sign-in only to
        # the host of its service, so each one maps to that host.
        self.sign_in_services = {
            service.slug: service.host
            for service in service_registry.declared()
            if service.Authentication.has_sign_in()
        }
        self.secret_fields = {
            manifest.name: {secret.name for secret in manifest.secrets}
            for manifest in manifests.values()
            if manifest.kind == "Service"
        } | self.python_services
        # The events that Druks publishes, and the event of each Watcher file.
        self.events = event_fields | {
            manifest.emits.name: set(manifest.emits.fields)
            for manifest in manifests.values()
            if manifest.kind == "Watcher"
        }
        # The events that a webhook publishes. A watcher declares its own event in
        # event_fields too, so a check after a load must not read the event there.
        self.webhook_events = {name for hook in webhook_registry.all() for name in hook.events}
        # The first Watcher file of each event.
        self.watchers = {}
        for manifest in manifests.values():
            if manifest.kind == "Watcher":
                self.watchers.setdefault(manifest.emits.name, manifest)
        # The event of each watcher on a sign-in: an event of the person who signed in.
        self.sign_in_events = {
            name: watcher
            for name, watcher in self.watchers.items()
            if watcher.watches in self.sign_in_services
        }

    def list_refusals(self) -> list[str]:
        """One line for each name that is taken, or that points to nothing."""
        refusals = []
        holders = {}
        record_holders = {}
        app_names = {
            manifest.name for manifest in self.manifests.values() if manifest.kind == "App"
        }
        for path, manifest in self.manifests.items():
            found = []
            holder = holders.setdefault(manifest.name, path)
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
                    for number, record in enumerate(manifest.records):
                        place = (path, number)
                        first = record_holders.setdefault(snake_name(record.name), place)
                        if first != place:
                            found.append(
                                (
                                    f"records.{number}.name",
                                    f"The record name '{record.name}' is taken by a "
                                    f"record of {first[0]}. An installation has one "
                                    "record of each name, because the name is the type "
                                    "of its runs. Give this record another name.",
                                )
                            )
                        table = f"{manifest.name}_{snake_name(record.name)}"
                        # A table belongs to the app with the longest name that starts it.
                        for other in sorted(app_names):
                            if len(other) > len(manifest.name) and table.startswith(f"{other}_"):
                                found.append(
                                    (
                                        f"records.{number}.name",
                                        f"The record '{record.name}' makes the table "
                                        f"'{table}', and each table that starts with "
                                        f"'{other}_' belongs to the App file '{other}'. "
                                        "Give this record another name.",
                                    )
                                )
                    found += self.check_app(manifest)
                case "Workflow":
                    prompts = {}
                    found += self.check_workflow(
                        manifest,
                        "",
                        None,
                        {},
                        manifest.instructions,
                        self.workflows,
                        prompts,
                        bare_start="",
                    )
                    found += self.check_prompts(manifest.instructions, {}, prompts)
                    found += self.check_unused_instructions(manifest.instructions, [manifest])
                case "Step":
                    found += self.check_step(manifest)
                case "Service":
                    found += self.check_service(manifest)
                case "Watcher":
                    found += self.check_watcher(manifest)
            refusals += [f"{path}: {key}: {reason}" for key, reason in found]
        # Two steps can use one instruction, and each use finds the same refusal.
        return list(dict.fromkeys(refusals))

    def check_type(self, entry, key, records):
        if entry.type and entry.type not in {*schemas.TYPES, *records, *self.secret_fields}:
            yield (
                f"{key}.type",
                f"'{entry.type}' names no type, no record of the app and no service. Use "
                f"{', '.join(schemas.TYPES)}, or the name of a record or a service.",
            )
        elif (
            entry.type in records
            # A record named like a service is refused by its name.
            and entry.type not in self.secret_fields
            and not entry.many
            and not any(field.key for field in records[entry.type].fields)
        ):
            # A value that links to one row holds the key of the row.
            yield (
                f"{key}.type",
                f"'{entry.name}' links to the record '{entry.type}', and '{entry.type}' has "
                "no key, so no value names one of its rows. Give "
                f"'{entry.type}' a field with 'key: true'.",
            )
        elif entry.type in self.secret_fields and entry.type not in self.sign_in_services:
            yield (
                f"{key}.type",
                f"'{entry.type}' is a service that nobody signs in to, so it cannot type a "
                "field. A field typed with a service holds one sign-in. Type the field with "
                "a service that people sign in to.",
            )
        elif entry.type in records and schemas.holds_a_sign_in(records[entry.type], records):
            yield (
                f"{key}.type",
                f"'{entry.name}' is typed with the record '{entry.type}', and the key of "
                f"'{entry.type}' is a sign-in. A row with a sign-in belongs to the person who "
                "signed in, so no other row and no value names it. Type "
                f"'{entry.name}' with another record, or make '{entry.type}' the record of "
                "the workflow.",
            )
        # An input and an output can hold fields. A field of a record cannot.
        for index, field in enumerate(getattr(entry, "fields", [])):
            if not field.is_typed:
                yield (
                    f"{key}.fields.{index}",
                    f"The field '{field.name}' has no type. Give it a 'type', 'choices' or "
                    "'fields'.",
                )
            yield from self.check_type(field, f"{key}.fields.{index}", records)

    def check_default(self, entry, declaration, key, records):
        """The ``default`` of the input ``entry`` fits ``declaration``, the part that
        gives its type."""
        if "default" in entry.model_fields_set:
            # The loader imports druks.workflows, which imports the loader of the apps,
            # which imports this module.
            from .loader import value_type  # noqa: PLC0415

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

    def check_sign_in_answer(self, answer, key, sign_in_key):
        """An agent or a script never names a sign-in. ``sign_in_key`` is the key of the
        record of the workflow when that key is a sign-in, because an answer with its name
        writes it."""
        if answer.type in self.sign_in_services or answer.name == sign_in_key:
            yield (
                key,
                f"The output '{answer.name}' would give a sign-in, and only the person who "
                "signed in names a sign-in. Give the output another name and another type.",
            )

    def check_secret(self, secret, key, sign_ins):
        """``sign_ins`` gives the service of each name with no dot that can give a sign-in
        to a box: the key of the record, or an input of a Step file."""
        slug, _, field = secret.partition(".")
        if not field:
            if secret not in sign_ins:
                yield (
                    key,
                    f"'{secret}' names no sign-in that a box can get. A name with no dot "
                    "names the key of the record when the key is typed with a service, or "
                    "an input of a Step file that is typed with a service. A workflow with "
                    "no record gets no sign-in, because each person who can use it sees "
                    "its runs. Name such a key, or a secret field of a service, such as "
                    "cloudflare.api_token.",
                )
            elif not self.sign_in_services[sign_ins[secret]]:
                yield (
                    key,
                    f"'{secret}' holds a sign-in to '{sign_ins[secret]}', and that service "
                    "declares no host. A box sends a sign-in only to the host of its "
                    "service. Name a sign-in of a service that declares a host.",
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
                "secret only of a service with a host and a pasted key. Name such a "
                "service.",
            )

    def check_columns(self, record, key, subjects):
        """Refuse each name of the ``columns`` of ``record`` that a list cannot show, and
        ``columns`` that leave out the key of a record that a workflow works on."""
        fields = {field.name: field for field in record.fields}
        for name in dict.fromkeys(record.columns):
            if name != "status" and name not in fields:
                yield (
                    key,
                    f"The column '{name}' of '{record.name}' is no field of the record. Name "
                    "a field of the record, or 'status'.",
                )
            elif record.columns.count(name) > 1:
                yield (
                    key,
                    f"The column '{name}' of '{record.name}' is here twice. Name it once.",
                )
            elif name in fields and fields[name].type == "markdown":
                yield (
                    key,
                    f"The column '{name}' of '{record.name}' is a markdown field, and a cell "
                    "of a list holds one line. Remove the column, or give the field the type "
                    "'text'.",
                )
        record_key = next((field.name for field in record.fields if field.key), None)
        if (
            record.columns
            and record.name in subjects
            and record_key
            and record_key not in record.columns
        ):
            yield (
                key,
                f"The columns of '{record.name}' leave out its key '{record_key}'. The key "
                "links a row of the list to its page. Add the key to 'columns'.",
            )

    def check_events(self, on_event, key):
        """Yield a refusal for each event that does not exist, for each filter on a
        field that its event does not have, and for each filter that asks for a kind of
        event that Druks drops."""
        for name, filters in on_event.items():
            if name not in self.events:
                yield (
                    key,
                    f"'{name}' names no event. Name an event that a webhook of Druks "
                    "publishes, such as repo.pushed, or the event of a Watcher file.",
                )
                continue
            for field, value in filters.items():
                if field not in self.events[name]:
                    yield (
                        f"{key}.{name}",
                        f"The event '{name}' has no field '{field}'. Its fields are: "
                        f"{', '.join(sorted(self.events[name])) or 'none'}.",
                    )
                # Only the JSON value is the kind that Druks drops. The text "true" is a
                # filter like any other.
                if field in DROPPED_EVENTS and value is DROPPED_EVENTS[field]:
                    yield (
                        f"{key}.{name}",
                        f"The filter '{field}: {json.dumps(value)}' asks for an event that "
                        "Druks drops for each workflow: a comment of a bot, the work of a "
                        "person who cannot write to the repository, or a pull request from "
                        "a fork. No such event starts a workflow. Remove the filter.",
                    )

    def check_script(self, script, shell, key):
        """Yield a refusal when the script does not parse. With the lint, yield one for
        each finding of ruff or shellcheck in a script that parses. A script with no
        ``shell`` is bash."""
        if shell == "python":
            linter = RUFF
            try:
                compile(script, key, "exec")
            except SyntaxError as error:
                yield key, f"Line {error.lineno} is not Python: {error.msg}. Correct it."
                return
        else:
            linter = SHELLCHECK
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
                yield key, f"Line {line} is not bash: {reason}. Correct it."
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
            for finding in json.loads(linted.stdout):
                if shell == "python":
                    line, code = finding["location"]["row"], finding["code"]
                else:
                    line, code = finding["line"], f"SC{finding['code']}"
                yield key, f"Line {line}: {tool} {code}: {finding['message']}"

    def check_app(self, app):
        if app.name in RESERVED_NAMES:
            yield (
                "name",
                f"An app cannot take the name '{app.name}'. Druks keeps that name for "
                "its own routes. Give the app another name.",
            )
        if app.python:
            # Python finds a top-level package and lists its modules without importing
            # it, so the check runs no code of the app.
            spec = importlib.util.find_spec(app.python)
            if spec and spec.submodule_search_locations:
                folders = spec.submodule_search_locations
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
        records = {record.name: record for record in app.records}
        subjects = {workflow.record for workflow in app.workflows}
        listers = {}
        for number, record in enumerate(app.records):
            if snake_name(record.name) in RESERVED_SEGMENTS:
                yield (
                    f"records.{number}.name",
                    f"A record cannot take the name '{record.name}'. Druks keeps that "
                    "name for its own routes of each app. Give the record another name.",
                )
            if record.name in self.secret_fields:
                yield (
                    f"records.{number}.name",
                    f"A record cannot take the name '{record.name}'. It is the name of a "
                    "service, and a field of that type holds one sign-in. Give the record "
                    "another name.",
                )
            for index, field in enumerate(record.fields):
                key = f"records.{number}.fields.{index}"
                yield from self.check_type(field, key, records)
                if (
                    field.many
                    and field.type in records
                    and schemas.holds_a_sign_in(record, records)
                ):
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
                elif field.many and field.type in records:
                    listers.setdefault(field.type, []).append(record.name)
            yield from self.check_columns(record, f"records.{number}.columns", subjects)
        try:
            graphlib.TopologicalSorter(listers).prepare()
        except graphlib.CycleError as error:
            # Each record of the circle lists the next one, and the last is the first.
            circle = error.args[1]
            chain = ", ".join(f"'{first}' lists '{second}'" for first, second in pairwise(circle))
            yield (
                f"records.{list(records).index(circle[0])}",
                f"These records list each other with no end: {chain}. Remove one of "
                "these 'many' fields.",
            )
        for number, record in enumerate(app.records):
            if not record.saves:
                continue
            place = f"records.{number}.saves"
            yield from self.check_events(record.saves.on_event, f"{place}.onEvent")
            key = next((field for field in record.fields if field.key), None)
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
                for name in record.saves.on_event:
                    if watcher := self.sign_in_events.get(name):
                        yield (
                            f"{place}.onEvent.{name}",
                            f"The record '{record.name}' has 'saves' on '{name}', the event "
                            f"of the watcher '{watcher.name}' on each sign-in to "
                            f"'{watcher.watches}'. A row shows to each person who can use the "
                            "app, and it would hold the items of one person. Remove the event "
                            "from 'saves', and take it with 'onEvent' in a workflow on a record "
                            f"whose key is typed with '{watcher.watches}'.",
                        )
                    # An unknown event takes its own refusal.
                    elif name in self.events and key.name not in self.events[name]:
                        yield (
                            f"{place}.onEvent.{name}",
                            f"The event '{name}' has no field with the name of the key of "
                            f"the record '{record.name}', so it finds no row to save. Its "
                            f"fields are: {', '.join(sorted(self.events[name])) or 'none'}. "
                            "Name the key of the record like one of them, or remove the "
                            "event from 'saves'.",
                        )
            if record.name in listers:
                yield (
                    place,
                    f"The record '{record.name}' has 'saves', and '{listers[record.name][0]}' "
                    "lists it in a 'many' field. A listed row belongs to the row that lists "
                    "it, and an event names no such row. Remove 'saves', or remove the "
                    "'many' field.",
                )
            if schemas.holds_a_sign_in(record, records):
                yield (
                    place,
                    f"The record '{record.name}' has 'saves', and its rows hold a sign-in. "
                    "A row with a sign-in belongs to the person who signed in, and an event "
                    "cannot give it that person yet. Remove 'saves', or remove the field "
                    "typed with a service.",
                )
        instructions = {}
        for number, instruction in enumerate(app.instructions):
            if instructions.setdefault(instruction.name, number) != number:
                yield (
                    f"instructions.{number}.name",
                    f"The app has two instructions with the name '{instruction.name}'. "
                    "Give this one another name.",
                )
        yield from self.check_unused_instructions(app.instructions, app.workflows)
        # Each workflow of the file, with the workflows that start it. A workflow
        # starts the workflows that listen to its record, and never itself that way.
        starters = {
            workflow.name: {
                *workflow.runs.on_workflow_finished,
                *(
                    other.name
                    for other in app.workflows
                    if other.record in workflow.runs.on_record_change
                    and other.name != workflow.name
                ),
            }
            for workflow in app.workflows
        }
        add_forms = {}
        workflows = {}
        prompts = {}
        for number, workflow in enumerate(app.workflows):
            place = f"workflows.{number}."
            if workflows.setdefault(workflow.name, number) != number:
                yield (
                    f"{place}name",
                    f"The app has two workflows with the name '{workflow.name}'. Give "
                    "this one another name.",
                )
            record = records.get(workflow.record)
            if workflow.record and not record:
                yield (
                    f"{place}record",
                    f"'{workflow.record}' names no record of the app. Name one of its "
                    "records, or add the record.",
                )
                continue
            schedule = workflow.runs.on_schedule
            has_cron = schedule and is_cron(schedule)
            # A change, a tick and a start at a time give no inputs, so only the row fills an
            # input of their run.
            bare_start, start = "", ""
            if workflow.runs.on_record_change:
                bare_start, start = "onRecordChange", "change"
            elif has_cron:
                bare_start, start = "onSchedule", "tick"
            elif record and any(
                field.name == schedule and field.type == "time" for field in record.fields
            ):
                bare_start, start = "onSchedule", "start at the time"
            yield from self.check_workflow(
                workflow,
                place,
                record,
                records,
                app.instructions,
                starters,
                prompts,
                bare_start=bare_start,
            )
            if record:
                for name in workflow.runs.on_workflow_finished:
                    finished = next((each for each in app.workflows if each.name == name), None)
                    # A name of a workflow of the file means that workflow, and else a
                    # Workflow file, which has no record.
                    finished_record = finished.record if finished else None
                    if (finished or name in self.workflows) and finished_record != record.name:
                        other = f"'{finished_record}'" if finished_record else "no record"
                        yield (
                            f"{place}runs.onWorkflowFinished",
                            f"The workflow '{workflow.name}' works on '{record.name}' and runs "
                            f"after '{name}', which works on {other}. Druks cannot tell which "
                            f"'{record.name}' the new run works on. Name a workflow on "
                            f"'{record.name}', or remove the record of '{workflow.name}'.",
                        )
            for name in workflow.runs.on_workflow_finished:
                finished = next((each for each in app.workflows if each.name == name), None)
                if (
                    not record
                    and finished
                    and finished.record
                    and schemas.holds_a_sign_in(records[finished.record], records)
                ):
                    yield (
                        f"{place}runs.onWorkflowFinished",
                        f"The workflow '{workflow.name}' has no record and runs after "
                        f"'{name}', whose rows of '{finished.record}' hold a sign-in. A run "
                        "with no record shows to each person who can use the app, and it "
                        "would get the values of the run of the person who signed in. Give "
                        f"'{workflow.name}' the record '{finished.record}', or remove '{name}' "
                        "from 'onWorkflowFinished'.",
                    )
            # The event of a watcher on a sign-in names the sign-in, and check_workflow
            # checks it.
            others = [name for name in workflow.runs.on_event if name not in self.sign_in_events]
            if others and record and schemas.holds_a_sign_in(record, records):
                yield (
                    f"{place}runs.onEvent",
                    f"The workflow '{workflow.name}' runs 'onEvent', and the rows of "
                    f"'{record.name}' hold a sign-in. An event starts its runs as the person of "
                    "the delivery or the default account, and a run on a sign-in must be the "
                    "run of the person who signed in. Remove 'onEvent', or use another record.",
                )
            if workflow.runs.on_record_add or bare_start:
                types = {field.name: field.type for field in record.fields} if record else {}
                no_field = f", which is no field of '{record.name}'" if record else ""
                for index, entry in enumerate(workflow.inputs):
                    # A run reads an input named like a field from the row.
                    is_required = not entry.optional and entry.name not in types
                    if (
                        workflow.runs.on_record_add
                        and is_required
                        and entry.many
                        and entry.type in records
                    ):
                        yield (
                            f"{place}inputs.{index}",
                            f"The workflow '{workflow.name}' runs 'onRecordAdd' and "
                            f"requires the input '{entry.name}', which holds rows of "
                            f"'{entry.type}'. The add takes no rows, so no add can start "
                            "the workflow. Make the input optional, or remove "
                            "'onRecordAdd'.",
                        )
                    elif bare_start and is_required:
                        yield (
                            f"{place}inputs.{index}",
                            f"The workflow '{workflow.name}' runs '{bare_start}' and "
                            f"requires the input '{entry.name}'{no_field}. A {start} gives "
                            f"no inputs, so no {start} can start the workflow. Make the "
                            f"input optional, or remove '{bare_start}'.",
                        )
                    # 'onWorkflowFinished' already refuses a required input that is no
                    # field.
                    elif (
                        workflow.runs.on_record_add
                        and record.saves
                        and is_required
                        and not workflow.runs.on_workflow_finished
                    ):
                        for event in record.saves.on_event:
                            if event in self.events and entry.name not in self.events[event]:
                                yield (
                                    f"{place}inputs.{index}",
                                    f"The workflow '{workflow.name}' runs 'onRecordAdd' on "
                                    f"'{record.name}', which the event '{event}' saves, and "
                                    f"requires the input '{entry.name}'{no_field}. The event "
                                    f"has no field '{entry.name}', so no '{event}' can start "
                                    "the workflow. Make the input optional, or remove "
                                    f"'{event}' from the 'saves' of '{record.name}'.",
                                )
                    # An input named like a field takes the type of the field.
                    declared = types.get(entry.name, entry.type)
                    if workflow.runs.on_record_add and declared:
                        first = add_forms.setdefault((record.name, entry.name), declared)
                        if first != declared:
                            yield (
                                f"{place}inputs.{index}",
                                f"The add form of '{record.name}' has the input "
                                f"'{entry.name}' twice, with the types '{first}' and "
                                f"'{declared}'. Give the input one type in each workflow "
                                "that runs 'onRecordAdd'.",
                            )
            if bare_start:
                unfilled = {entry.name for entry in workflow.inputs} - types.keys()
                for name in workflow.needs:
                    first = name.split(".")[0]
                    if first in unfilled:
                        yield (
                            f"{place}needs",
                            f"The workflow '{workflow.name}' runs '{bare_start}' and needs "
                            f"'{name}' from the input '{first}'{no_field}. A "
                            f"{start} gives no inputs, so the need is always empty, and no "
                            f"{start} starts the workflow. Need a field of the record, or "
                            "remove the need.",
                        )
            elif workflow.runs.on_record_add and record.saves:
                unfilled = {entry.name for entry in workflow.inputs} - types.keys()
                for event in record.saves.on_event:
                    for name in workflow.needs:
                        first = name.split(".")[0]
                        if (
                            first in unfilled
                            and event in self.events
                            and first not in self.events[event]
                        ):
                            yield (
                                f"{place}needs",
                                f"The workflow '{workflow.name}' runs 'onRecordAdd' on "
                                f"'{record.name}', which the event '{event}' saves, and needs "
                                f"'{name}' from the input '{first}'{no_field}. The event has "
                                f"no field '{first}', so the need is always empty, and no "
                                f"'{event}' starts the workflow. Need a field of the record or "
                                "of the event, or remove the need.",
                            )
        yield from self.check_prompts(app.instructions, records, prompts)
        named = {instruction.name: instruction for instruction in app.instructions}
        placed = [
            workflow
            for workflow in app.workflows
            if not workflow.record or workflow.record in records
        ]
        for number, instruction in enumerate(app.instructions):
            for index, output in enumerate(instruction.outputs):
                declarations = schemas.list_declarations(
                    output, instruction, placed, records, named, self.steps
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
        workers = {workflow.record for workflow in app.workflows}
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
            if field.many
            and field.type in records
            and not any(each.key for each in records[field.type].fields)
        ]
        for key, record, field, listed in keyless:
            loss = (
                f"The record '{listed.name}' has no key, so an answer named "
                f"'{field.name}' replaces all its rows."
            )
            fix = f"Give '{listed.name}' a field with 'key: true'."
            if (record.name, field.name) in answers:
                if listed.name in workers:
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
            elif listed.name not in workers and not listed.saves:
                yield (
                    key,
                    f"Nothing writes the record '{listed.name}'. No workflow works on "
                    f"it, and no step of a workflow on '{record.name}' gives an output "
                    f"named '{field.name}'. Add that output to a step, or remove the "
                    "field.",
                )

    def check_unused_instructions(self, instructions, workflows):
        """No workflow gives a type to an output of an instruction that no step of
        ``workflows`` uses, so each of its outputs is typed."""
        used = {step.instruction for workflow in workflows for step in workflow.steps}
        for number, instruction in enumerate(instructions):
            key = f"instructions.{number}"
            if instruction.name not in used:
                yield from self.check_documents(instruction, f"{key}.outputs", [])
                for index, output in enumerate(instruction.outputs):
                    if not schemas.find_declaration(output, []):
                        yield (
                            f"{key}.outputs.{index}",
                            f"The output '{output.name}' has only a name, and no step "
                            f"uses the instruction '{instruction.name}', so nothing gives "
                            "its type. Give the output a 'type'.",
                        )

    def list_answers(self, step, instructions):
        """The outputs that a step gives: its own, those of its instruction and those
        of its Step file."""
        answers = list(step.outputs)
        for instruction in instructions:
            if instruction.name == step.instruction:
                answers += instruction.outputs
        if step.uses in self.steps:
            answers += self.steps[step.uses].outputs
        return answers

    def check_documents(self, instruction, key, givers):
        """One call of an instruction keeps one document, so an instruction has at most
        one ``markdown`` output. ``givers`` give the type of an output with only a name."""
        documents = [
            output.name
            for output in instruction.outputs
            if (schemas.find_declaration(output, givers) or output).type == "markdown"
        ]
        if len(documents) > 1:
            names = " and ".join(f"'{name}'" for name in documents)
            yield (
                key,
                f"The instruction '{instruction.name}' has {len(documents)} 'markdown' "
                f"outputs: {names}. One call keeps one document. Give the others the type "
                "'text'.",
            )

    def check_prompts(self, instructions, records, prompts):
        """Check the prompt of each instruction that a step uses, against the record and
        the values of each of those steps. ``prompts`` holds them by instruction. Check
        each ``value`` of its outputs in the same way. A ``value`` also reads the outputs
        that the agent answers, because Druks fills it after the answer."""
        for index, instruction in enumerate(instructions):
            if instruction.name in prompts:
                if instruction.prompt:
                    yield from check_template(
                        instruction.prompt,
                        f"instructions.{index}.prompt",
                        records,
                        prompts[instruction.name],
                    )
                answered = {output.name for output in instruction.outputs if not output.value}
                for position, output in enumerate(instruction.outputs):
                    if output.value:
                        yield from check_template(
                            output.value,
                            f"instructions.{index}.outputs.{position}.value",
                            records,
                            [
                                (record, values | answered)
                                for record, values in prompts[instruction.name]
                            ],
                        )

    def check_workflow(
        self, workflow, place, record, records, instructions, starters, prompts, *, bare_start
    ):
        """Check one workflow. Add the record and the values of each step that uses an
        instruction to ``prompts``, so that ``check_prompts`` reads each prompt once.
        ``bare_start`` names the start of the workflow that gives no inputs, and the app
        loop refuses each required input that is no field for it."""
        fields = {field.name: field for field in record.fields} if record else {}
        # A step writes an answer named like a field to the row, so it would write the key.
        sign_in_key = None
        if record and schemas.holds_a_sign_in(record, records):
            sign_in_key = next(field.name for field in record.fields if field.key)
        sign_ins = {sign_in_key: fields[sign_in_key].type} if sign_in_key else {}
        numbered = {
            instruction.name: (number, instruction)
            for number, instruction in enumerate(instructions)
        }
        values = schemas.FACTS | {entry.name for entry in workflow.inputs}
        outputs = [
            (f"{place}outputs.{index}", output) for index, output in enumerate(workflow.outputs)
        ]
        givers = schemas.list_typed_values(
            workflow,
            records,
            {instruction.name: instruction for instruction in instructions},
            self.steps,
        )

        inputs = {entry.name for entry in workflow.inputs}
        # The events that exist. An unknown one takes its own refusal.
        events = [name for name in workflow.runs.on_event if name in self.events]
        for index, entry in enumerate(workflow.inputs):
            yield from self.check_type(entry, f"{place}inputs.{index}", records)
            yield from self.check_sign_in_input(entry, f"{place}inputs.{index}")
            if workflow.runs.on_demand and entry.name in ("repeat", "report_to"):
                yield (
                    f"{place}inputs.{index}",
                    f"The workflow '{workflow.name}' runs 'onDemand' and has the input "
                    f"'{entry.name}'. Its Start form uses the names repeat and report_to "
                    "for a repeat. Give the input another name.",
                )
            if (
                workflow.runs.on_workflow_finished
                and not bare_start
                and not entry.optional
                and entry.name not in fields
            ):
                no_field = f", which is no field of '{record.name}'" if record else ""
                yield (
                    f"{place}inputs.{index}",
                    f"The workflow '{workflow.name}' runs 'onWorkflowFinished' and requires "
                    f"the input '{entry.name}'{no_field}. A finished run can leave any value "
                    "empty. Make the input optional, and name it in 'needs' when the "
                    "workflow cannot run without it.",
                )
            elif not bare_start and not entry.optional and entry.name not in fields:
                no_field = f", which is no field of '{record.name}'" if record else ""
                for event in events:
                    if entry.name not in self.events[event]:
                        yield (
                            f"{place}inputs.{index}",
                            f"The workflow '{workflow.name}' runs 'onEvent' on '{event}' and "
                            f"requires the input '{entry.name}'{no_field}. The event has no "
                            f"field '{entry.name}', so no '{event}' can start the workflow. "
                            f"Make the input optional, or remove '{event}' from 'onEvent'.",
                        )
            if not schemas.find_declaration(entry, list(fields.values())):
                yield (
                    f"{place}inputs.{index}",
                    f"The input '{entry.name}' has only a name, and the workflow has no "
                    "field of a record with that name. Give the input a 'type'.",
                )
            # An entry with only choices is a text.
            elif (
                entry.is_typed
                and entry.name in fields
                and (entry.type or "text", bool(entry.many))
                != (fields[entry.name].type or "text", bool(fields[entry.name].many))
            ):
                yield (
                    f"{place}inputs.{index}",
                    f"The input '{entry.name}' has the name of a field of the record, and "
                    "its 'type' or its 'many' is not that of the field. A run writes the "
                    "input to the field. Remove the 'type' of the input, or give the input "
                    "another name.",
                )
            else:
                # The add writes the default of an input named like a field to the field.
                yield from self.check_default(
                    entry, fields.get(entry.name, entry), f"{place}inputs.{index}", records
                )
        # An input named like a field is that field.
        repositories = [
            f"the field '{name}'" for name, field in fields.items() if field.type == "repository"
        ] + [
            f"the input '{entry.name}'"
            for entry in workflow.inputs
            if entry.type == "repository" and entry.name not in fields
        ]
        if len(repositories) > 1:
            yield (
                f"{place}inputs",
                f"The workflow '{workflow.name}' has {' and '.join(repositories)}, each of the "
                "type 'repository'. A run works in one repository. Keep one, and give each "
                "other one the type 'text'.",
            )
        # The box of a run in its repository holds the token of the GitHub App under the
        # name of the service, and a box holds one secret under a name.
        if repositories and sign_ins.get(sign_in_key) == Github.slug:
            for number, step in enumerate(workflow.steps):
                holder = self.steps.get(step.uses, step)
                if any("." not in secret for secret in holder.secrets):
                    yield (
                        f"{place}steps.{number}.secrets",
                        f"The workflow '{workflow.name}' works in {repositories[0]}, and its "
                        f"step '{step.name}' gives its box the sign-in to {Github.slug}. The "
                        f"box of the run holds the token of the GitHub App as {Github.slug} "
                        "already, and a box holds one secret under a name. Remove the "
                        "sign-in from the step, or give the repository the type 'text'.",
                    )
        for name in workflow.runs.on_record_change:
            if name != record.name and schemas.holds_a_sign_in(record, records):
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
            # A field with an unknown type takes its own refusal, and it can be the link.
            elif (
                name != record.name
                and not any(field.type == name for field in fields.values())
                and all(
                    field.type in {None, *schemas.TYPES, *records, *self.secret_fields}
                    for field in fields.values()
                )
            ):
                yield (
                    f"{place}runs.onRecordChange",
                    f"The workflow '{workflow.name}' works on '{record.name}', and "
                    f"'{record.name}' does not link to '{name}', so no change of a '{name}' "
                    f"reaches a row. Give '{record.name}' a field typed with '{name}', or "
                    f"remove '{name}' from 'onRecordChange'.",
                )
        for name in workflow.runs.on_workflow_finished:
            if name not in self.workflows | starters:
                yield (
                    f"{place}runs.onWorkflowFinished",
                    f"'{name}' names no workflow. Name a Workflow file, or a workflow of "
                    "this file.",
                )
        yield from self.check_events(workflow.runs.on_event, f"{place}runs.onEvent")
        if not bare_start:
            unfilled = inputs - fields.keys()
            for event in events:
                for need in workflow.needs:
                    first = need.split(".")[0]
                    if first in unfilled and first not in self.events[event]:
                        no_field = f", which is no field of '{record.name}'" if record else ""
                        yield (
                            f"{place}needs",
                            f"The workflow '{workflow.name}' runs 'onEvent' on '{event}' and "
                            f"needs '{need}' from the input '{first}'{no_field}. The event has "
                            f"no field '{first}', so the need is always empty, and no "
                            f"'{event}' starts the workflow. Need a field of the record or "
                            "of the event, or remove the need.",
                        )
        for name in workflow.runs.on_event:
            watcher = self.sign_in_events.get(name)
            if watcher and sign_ins.get(sign_in_key) != watcher.watches:
                taker = f"A run on a row of '{record.name}'" if record else "A run with no record"
                yield (
                    f"{place}runs.onEvent.{name}",
                    f"The workflow '{workflow.name}' runs 'onEvent' on '{name}', the event of "
                    f"the watcher '{watcher.name}' on each sign-in to '{watcher.watches}'. "
                    f"{taker} shows to each person who can use the app, and it would get the "
                    f"items of one person. Give '{workflow.name}' a record whose key is typed "
                    f"with '{watcher.watches}'.",
                )
        if record:
            keys = {field.name for field in record.fields if field.key}
            for name in workflow.runs.on_event:
                # The event of a watcher on a sign-in finds the row by its sign-in.
                if (
                    name in self.events
                    and name not in self.sign_in_events
                    and not keys & self.events[name]
                ):
                    yield (
                        f"{place}runs.onEvent.{name}",
                        f"The event '{name}' has no field with the name of the key of "
                        f"the record '{record.name}', so it finds no record to work "
                        f"on. Its fields are: {', '.join(sorted(self.events[name])) or 'none'}. "
                        "Name the key of the record like one of them, or remove the "
                        "record from the workflow.",
                    )
        try:
            graphlib.TopologicalSorter(starters).prepare()
        except graphlib.CycleError as error:
            # Each workflow of the circle starts the next one, and the last is the
            # first. The first one takes the refusal, so one circle is one line.
            circle = error.args[1]
            if circle[0] == workflow.name:
                chain = ", ".join(
                    f"'{first}' starts '{second}'" for first, second in pairwise(circle)
                )
                yield (
                    f"{place}runs",
                    f"These workflows start each other with no end: {chain}. Remove one "
                    "of these starts from 'onRecordChange' or 'onWorkflowFinished'.",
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
        for name in workflow.needs:
            # A start reads a name with a dot through the fields of the record.
            if name not in values and not (record and has_field(record, name.split("."), records)):
                yield (
                    f"{place}needs",
                    f"'{name}' names a value that no input and no field gives. Name an "
                    "input of the workflow or a field of its record.",
                )

        for number, step in enumerate(workflow.steps):
            key = f"{place}steps.{number}"
            for word in ("needs", "ask"):
                for name in getattr(step, word):
                    if not is_given(name, record, records, values):
                        yield (
                            f"{key}.{word}",
                            f"'{name}' names a value that no input, field or earlier "
                            "output gives. Name an input, a field of the record, or an "
                            "output of an earlier step.",
                        )
                    # A step reads its record one link deep, so a longer name is always empty.
                    elif name.count(".") > 1:
                        yield (
                            f"{key}.{word}",
                            f"'{name}' reads through more than one link. A step reads a "
                            "field of its record or a field of a linked row, such as "
                            "product.profile. Name a value that one link reaches.",
                        )
                    elif word == "ask":
                        declaration = schemas.find_asked(name, workflow, records, givers)
                        if not (declaration and schemas.get_asked_form(declaration, records)):
                            yield (
                                f"{key}.ask",
                                f"'{name}' holds a value that an 'ask' step cannot show. "
                                "An 'ask' step shows a text, a markdown, rows, and each "
                                "item of a 'many' text as a question. Name a value of one "
                                "of these types.",
                            )
            for secret in step.secrets:
                yield from self.check_secret(secret, f"{key}.secrets", sign_ins)
            if step.run:
                yield from self.check_script(step.run, step.shell, f"{key}.run")
            given = self.list_answers(step, instructions)
            for answer in given:
                yield from self.check_sign_in_answer(answer, key, sign_in_key)
            for index, output in enumerate(step.outputs):
                outputs.append((f"{key}.outputs.{index}", output))
                if step.instruction and not output.value:
                    yield (
                        f"{key}.outputs.{index}",
                        f"The step calls an instruction, and nothing gives its output "
                        f"'{output.name}'. The agent answers only the outputs of the "
                        "instruction. Move the output to the instruction, or give it a "
                        "'value'.",
                    )
                if output.value:
                    yield from check_template(
                        output.value, f"{key}.outputs.{index}.value", records, [(record, values)]
                    )
            if step.instruction in numbered:
                index, instruction = numbered[step.instruction]
                prompts.setdefault(step.instruction, []).append((record, set(values)))
                yield from self.check_documents(
                    instruction, f"instructions.{index}.outputs", givers
                )
                outputs += [
                    (f"instructions.{index}.outputs.{position}", output)
                    for position, output in enumerate(instruction.outputs)
                ]
            elif step.instruction:
                yield (
                    f"{key}.instruction",
                    f"'{step.instruction}' names no instruction of the file. Name one of "
                    "its instructions, or add the instruction.",
                )
            if step.uses in self.steps:
                types = {entry.name: entry.type for entry in self.steps[step.uses].inputs}
                for secret in self.steps[step.uses].secrets:
                    if (
                        types.get(secret) in self.sign_in_services
                        and sign_ins.get(secret) != types[secret]
                    ):
                        yield (
                            f"{key}.uses",
                            f"The Step file '{step.uses}' gives its box the sign-in "
                            f"'{secret}', and the key of the record is no '{types[secret]}' "
                            f"named '{secret}'. A Step file gets only the sign-in that the "
                            "key of the row holds. Use it in a workflow whose record has "
                            "that key.",
                        )
                for entry in self.steps[step.uses].inputs:
                    if (
                        entry.is_required
                        and "default" not in entry.model_fields_set
                        and not is_given(entry.name, record, records, values)
                    ):
                        yield (
                            f"{key}.uses",
                            f"The Step file '{step.uses}' needs the input '{entry.name}', "
                            "and no input, field or earlier output has that name. Give "
                            "the workflow an input, a field of its record or an output "
                            f"of an earlier step with the name '{entry.name}'.",
                        )
            elif step.uses:
                yield (
                    f"{key}.uses",
                    f"'{step.uses}' names no Step file. Add the Step file, or correct the name.",
                )
            values |= {output.name for output in given}
            if step.ask:
                values.add("answers")

        for key, output in outputs:
            yield from self.check_type(output, key, records)
            if not schemas.find_declaration(output, givers):
                yield (
                    key,
                    f"The output '{output.name}' has only a name, and no field of the "
                    "record and no output of a step or an instruction has that name. "
                    "Give the output a 'type'.",
                )
        for index, output in enumerate(workflow.outputs):
            yield from self.check_sign_in_answer(output, f"{place}outputs.{index}", sign_in_key)
            if output.name in inputs:
                yield (
                    f"{place}outputs.{index}.name",
                    f"The workflow has an input and an output with the name '{output.name}'. "
                    "Give the output another name.",
                )
            if output.value:
                yield (
                    f"{place}outputs.{index}.value",
                    f"The output '{output.name}' of the workflow has a 'value'. Only an "
                    "output of a step takes one. Move the 'value' to an output of a step "
                    "with this name.",
                )
        values |= set(fields) | {output.name for output in workflow.outputs}
        for number, step in enumerate(workflow.steps):
            if step.name in values:
                yield (
                    f"{place}steps.{number}.name",
                    f"The step '{step.name}' has the name of a value of its workflow. "
                    "'needs' names values, never steps. Give the step another name.",
                )

    def check_step(self, step):
        values = schemas.FACTS | {entry.name for entry in step.inputs}
        for word in ("inputs", "outputs"):
            for index, entry in enumerate(getattr(step, word)):
                yield from self.check_type(entry, f"{word}.{index}", {})
                if not entry.is_typed:
                    yield (
                        f"{word}.{index}",
                        f"'{entry.name}' has only a name. Each workflow that uses a Step "
                        "file has its own record, so no field gives the type. Give it a "
                        "'type', 'choices' or 'fields'.",
                    )
        for index, entry in enumerate(step.inputs):
            yield from self.check_sign_in_input(entry, f"inputs.{index}")
            if entry.is_typed:
                yield from self.check_default(entry, entry, f"inputs.{index}", {})
        for index, output in enumerate(step.outputs):
            yield from self.check_sign_in_answer(output, f"outputs.{index}", None)
            if output.value:
                yield from check_template(
                    output.value, f"outputs.{index}.value", {}, [(None, values)]
                )
        sign_ins = {
            entry.name: entry.type for entry in step.inputs if entry.type in self.sign_in_services
        }
        for secret in step.secrets:
            yield from self.check_secret(secret, "secrets", sign_ins)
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
        elif (
            watcher.watches not in self.sign_in_services
            and watcher.watches in self.services_no_box_holds
        ):
            yield (
                "watches",
                f"People do not sign in to '{watcher.watches}', and it has no host with a "
                "pasted secret, so a script cannot reach it. Watch a service that people sign "
                "in to, or a service with a host and a pasted secret, such as a Service file.",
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
        yield from self.check_script(watcher.run, watcher.shell, "run")


def check_manifests(
    paths: list[Path], installation: Path | None = None, lint: bool = False
) -> dict[Path, schemas.Manifest]:
    """Check the given manifest files together with the files of ``installation``, as
    one installation, and return each file as the check read it. A given file
    replaces an installed file with the same file name. The check reads every file
    before it raises, so one ``ManifestError`` holds every refusal of every file. It
    resolves the names and parses the scripts only when each file has the right
    shape. With ``lint``, a finding of ruff or shellcheck in a script is a refusal
    too."""
    refusals = []
    installed = []
    if installation:
        if not installation.is_dir():
            refusals.append(f"{installation}: The folder does not exist.")
        given = {path.name for path in paths}
        installed = [path for path in sorted(installation.glob("*.yaml")) if path.name not in given]
    manifests = {}
    for path in [*installed, *paths]:
        try:
            manifests[path] = MANIFEST.validate_python(
                yaml.load(path.read_text(), Loader=UniqueKeyLoader)
            )
        except OSError as error:
            refusals.append(f"{path}: {error.strerror}")
        except yaml.YAMLError as error:
            refusals.append(f"{path}: {' '.join(str(error).split())}")
        except pydantic.ValidationError as error:
            for refusal in error.errors():
                # The first place of a refusal inside a file is its kind, which is
                # not a key of the file.
                key = ".".join(str(place) for place in refusal["loc"][1:])
                refusals.append(": ".join(filter(None, [str(path), key, refusal["msg"]])))
    if not refusals:
        refusals = Installation(manifests, lint=lint).list_refusals()
    if refusals:
        raise ManifestError("\n".join(refusals))
    return manifests
