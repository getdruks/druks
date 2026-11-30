import importlib
import importlib.util
import inspect
import sys
from datetime import datetime
from decimal import Decimal
from importlib.machinery import ModuleSpec
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Annotated, Literal

import pydantic
from sqlalchemy import ForeignKey, Numeric, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from druks import models, registry
from druks.apps import App
from druks.durable import FatalError
from druks.manifests import schemas
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.settings import get_settings

from . import exceptions
from .settings import field_kind

if TYPE_CHECKING:
    from importlib.metadata import EntryPoint
    from pathlib import Path
    from types import ModuleType

    from fastapi import FastAPI

_GROUP = "druks.apps"


class Number(TypeDecorator):
    """The column of a ``number`` field. It gives a whole number as an int and each
    other number as a float, so 12 stays 12 and 1.5 stays 1.5."""

    impl = Numeric
    cache_ok = True

    def process_result_value(self, value: Decimal | None, dialect: object) -> int | float | None:
        # Zero is a number of the column, so only None means that it is empty.
        if value is None:
            return value
        return int(value) if value == value.to_integral_value() else float(value)


def load_installed_apps() -> None:
    """Fill the apps registry with every installed app and every App file of
    ``<data_dir>/manifests/`` that druks.toml leaves enabled. Check the manifest files
    of that folder as one installation, and file the workflow and the instructions of
    each Workflow file in the registries of the installation. Check that each secret
    file of an app names a Secret setting of it. A process calls this once where it
    starts."""
    # A model can name a model of another package: Account.teams names Team. The
    # name resolves only when that package is loaded, so a process loads it here.
    import druks.teams.models  # noqa: F401

    settings = get_settings()
    tables = settings.apps
    entries = entry_points(group=_GROUP)
    disabled = {name for name, table in tables.items() if not table.get("enabled", True)}
    registry.app_registry.clear()
    registry.workflow_registry.clear()
    registry.instruction_registry.clear()
    for entry in entries:
        if entry.name in disabled:
            continue
        app = entry.load()
        if not (isinstance(app, type) and issubclass(app, App)):
            raise TypeError(f"app entry point {entry.name!r} is not an App")
        if app.name != entry.name:
            raise exceptions.MalformedApp(
                f"app {entry.name!r} entry point resolves to an App named "
                f"{app.name!r} — the entry-point name must match App.name"
            )
        registry.app_registry.register(app)
    manifests = {}
    if any(settings.manifests_dir.glob("*.yaml")):
        # A service and an event register when Python imports the module that
        # declares them, and a manifest file can name each one.
        for app in registry.app_registry.all():
            import_app_models(app)
            app.discover()
        manifests = check_manifests([], installation=settings.manifests_dir)
    installed = {entry.name for entry in entries}
    files = {manifest.name: path for path, manifest in manifests.items() if manifest.kind == "App"}
    for name, path in files.items():
        if name in installed:
            raise ManifestError(
                f"{path}: name: An installed Python app has the name '{name}'. An App "
                "file cannot take it. Give the app of the file another name."
            )
    for name in tables:
        if name not in installed | set(files):
            raise exceptions.AppNotFound(
                f"druks.toml or a secret file configures the app {name!r}, and no installed "
                f"package and no App file provides it. Remove [apps.{name}] and each file "
                f"apps.{name}.*."
            )
    step_files = {
        manifest.name: manifest for manifest in manifests.values() if manifest.kind == "Step"
    }
    subject_apps = {
        workflow.subject.subject_type: app.name
        for app in registry.app_registry.all()
        for workflow in app.workflows.all()
        if workflow.subject
    }
    for name, path in files.items():
        if name in disabled:
            continue
        for number, record in enumerate(manifests[path].records):
            subject_type = models.snake_name(record.name)
            if subject_type in subject_apps:
                # A run names its subject by the type alone, and the type of a
                # record is its bare name.
                raise ManifestError(
                    f"{path}: records.{number}.name: The Python app "
                    f"'{subject_apps[subject_type]}' has a subject of the type "
                    f"'{subject_type}'. A record cannot take that name. Give the record "
                    "another name."
                )
        # The app has no Python code. Its package is only in memory, so Druks finds
        # no module and no folder under it.
        package = f"druks_manifest_{name}"
        sys.modules[package] = importlib.util.module_from_spec(
            ModuleSpec(package, None, is_package=True)
        )
        described = manifests[path].model_dump(
            include={"name", "icon", "description"}, exclude_none=True
        )
        # An instruction registers when Python makes the class that holds it.
        instructions = declare_instructions(
            path,
            manifests[path].instructions,
            workflows=manifests[path].workflows,
            records={record.name: record for record in manifests[path].records},
            step_files=step_files,
        )
        app = type(name, (App,), {**described, **instructions, "package": package})
        registry.app_registry.register(app)
        declare_records(app, manifests[path])
        declare_workflows(app, manifests[path])
    for path, manifest in manifests.items():
        if manifest.kind == "Workflow":
            instructions = declare_instructions(
                path, manifest.instructions, workflows=[manifest], records={}, step_files=step_files
            )
            for name, instruction in instructions.items():
                # No App holds the instruction, so no __set_name__ gives it its id.
                object.__setattr__(instruction, "id", f"{manifest.name}.{name}")
                registry.instruction_registry.register(instruction)
            # The workflow belongs to no app.
            declare_workflow(manifest, records={}, attributes={"app": ""})
    for name, table in tables.items():
        app = registry.app_registry.get(name)
        fields = app.settings_model.model_fields if app and app.settings_model else {}
        for field in set(table) - {"enabled"}:
            if field not in fields or field_kind(fields[field]) != "secret":
                raise exceptions.SecretFileError(
                    f"The file apps.{name}.{field} in DRUKS_SECRETS_DIR names no Secret "
                    "setting of an enabled app. Remove the file."
                )


def declare_records(app: type[App], manifest: schemas.App) -> None:
    """Make one table class for each record of an App file, in the module
    ``<package>.manifest``, which is only in memory. A record that a workflow of the
    file works on is a ``StoredSubject``, and each other record is a ``Model``. Each
    field is one column. A ``many`` field that lists a record is no column: the listed
    record links to the row that holds it."""
    name = f"{app.package}.manifest"
    module = sys.modules[name] = importlib.util.module_from_spec(ModuleSpec(name, None))
    records = {record.name for record in manifest.records}
    subjects = {workflow.record for workflow in manifest.workflows}
    owners = {
        field.type: record.name
        for record in manifest.records
        for field in record.fields
        if field.many and field.type in records
    }
    plain_types = {"number": float, "boolean": bool, "time": datetime}
    for record in manifest.records:
        annotations = {}
        attributes = {}
        constraints = []
        if record.name not in subjects:
            annotations["id"] = Mapped[int]
            attributes["id"] = mapped_column(primary_key=True)
        owner = owners.get(record.name)
        if owner:
            owner_link = f"{models.snake_name(owner)}_id"
            annotations[owner_link] = Mapped[int]
            attributes[owner_link] = mapped_column(
                ForeignKey(f"{app.table_prefix}{models.snake_name(owner)}.id", ondelete="CASCADE")
            )
        for field in record.fields:
            if field.many and field.type in records:
                continue
            column_type = []
            python_type = plain_types.get(field.type, str)
            if field.many:
                python_type = list
            elif field.type in records:
                python_type = int
                column_type = [
                    ForeignKey(
                        f"{app.table_prefix}{models.snake_name(field.type)}.id", ondelete="SET NULL"
                    )
                ]
            elif field.type == "number":
                column_type = [Number]
            annotations[field.name] = (
                Mapped[python_type] if field.key else Mapped[python_type | None]
            )
            # The key of a listed record is unique only among the rows of one owner row.
            attributes[field.name] = mapped_column(*column_type, unique=field.key and not owner)
            if field.key:
                attributes["__str__"] = lambda self, key=field.name: str(getattr(self, key))
                if owner:
                    constraints.append(UniqueConstraint(owner_link, field.name))
        model = type(
            record.name,
            (models.StoredSubject if record.name in subjects else models.Model,),
            {
                "__module__": name,
                "__annotations__": annotations,
                "__table_args__": tuple(constraints),
                **attributes,
            },
        )
        setattr(module, record.name, model)


def value_type(entry: schemas.Entry, records: dict[str, schemas.Record]):
    """The type of a value of a field, an input or an output, with its choices and
    its limits. A ``many`` entry typed with a record holds rows of it, and each other
    entry typed with a record holds the key of one row."""
    # The import is here because druks.workflows imports this module.
    from druks.workflows import InstructionOutput

    fields = getattr(entry, "fields", [])
    if entry.many and entry.type in records:
        fields = records[entry.type].fields
    if fields:
        columns = {field.name: value_type(field, records) for field in fields}
        python_type = pydantic.create_model(
            entry.name,
            __base__=InstructionOutput,
            **{
                field.name: (columns[field.name] if field.key else columns[field.name] | None, ...)
                for field in fields
            },
        )
    elif entry.choices:
        python_type = Literal[tuple(entry.choices)]
    elif entry.type == "number":
        # A limit on the pair of types does not reach the schema that the agent reads.
        limits = pydantic.Field(ge=entry.minimum, le=entry.maximum)
        python_type = Annotated[int, limits] | Annotated[float, limits]
    elif entry.type == "boolean":
        python_type = bool
    elif entry.type == "time":
        python_type = datetime
    else:
        python_type = Annotated[str, pydantic.Field(max_length=entry.max_length)]
    if entry.many:
        python_type = Annotated[list[python_type], pydantic.Field(max_length=entry.max_items)]
    return python_type


def declare_instructions(
    path: "Path",
    instructions: list[schemas.Instruction],
    *,
    workflows: list[schemas.AppWorkflow] | list[schemas.Workflow],
    records: dict[str, schemas.Record],
    step_files: dict[str, schemas.Step],
) -> dict:
    """Make one ``Instruction`` for each instruction of a manifest file, by its name. Its
    contract has one field for each output that the agent gives. An output with a
    ``value`` is not in the contract, because Druks fills it. ``path`` is the file,
    for the refusal of an output that the contract cannot hold. ``workflows`` and
    ``records`` are those of the file."""
    # The import is here because druks.workflows imports this module.
    from druks.workflows import Instruction, InstructionOutput

    for number, instruction in enumerate(instructions):
        for index, output in enumerate(instruction.outputs):
            if hasattr(InstructionOutput, output.name):
                raise ManifestError(
                    f"{path}: instructions.{number}.outputs.{index}.name: An output of an "
                    f"instruction cannot take the name '{output.name}'. Each answer of an "
                    "agent has an attribute of that name. Give the output another name."
                )
    outputs = {instruction.name: instruction.outputs for instruction in instructions}
    declarations = {}
    for instruction in instructions:
        # An output with only a name takes its type from the record, or from an
        # output, of a workflow that uses the instruction.
        givers = [
            giver
            for workflow in workflows
            if any(step.instruction == instruction.name for step in workflow.steps)
            for giver in (
                *(records[workflow.record].fields if workflow.record else []),
                *workflow.outputs,
                *(
                    output
                    for step in workflow.steps
                    for output in (
                        *step.outputs,
                        *(outputs[step.instruction] if step.instruction else []),
                        *(step_files[step.uses].outputs if step.uses else []),
                    )
                ),
            )
            if giver.type or giver.value
        ]
        answers = {}
        for output in instruction.outputs:
            if output.value:
                continue
            declared = output
            if not output.type:
                declared = next(giver for giver in givers if giver.name == output.name)
            python_type = value_type(declared, records)
            answers[output.name] = (python_type | None if output.optional else python_type, ...)
        declarations[instruction.name] = Instruction(
            contract=pydantic.create_model(
                f"{instruction.name}_output", __base__=InstructionOutput, **answers
            ),
            include_plugins=False,
            include_mcp=False,
            **instruction.model_dump(include={"prompt", "description"}, exclude_none=True),
        )
    return declarations


def declare_workflows(app: type[App], manifest: schemas.App) -> None:
    """Make one ``Workflow`` class for each workflow of an App file. The module of the
    class is ``<package>.manifest``, so the class finds its app. The subject of a
    workflow is the class of its record."""
    module = f"{app.package}.manifest"
    records = {record.name: record for record in manifest.records}
    for workflow in manifest.workflows:
        attributes = {"__module__": module}
        if workflow.record:
            attributes["subject"] = getattr(sys.modules[module], workflow.record)
        declare_workflow(workflow, records=records, attributes=attributes)


def declare_workflow(
    workflow: schemas.AppWorkflow | schemas.Workflow,
    *,
    records: dict[str, schemas.Record],
    attributes: dict,
) -> None:
    """Make the ``Workflow`` class of one workflow of a manifest file, with
    ``attributes`` in its body. Its inputs are the inputs of the file. Druks runs no
    kind of step yet, so a run fails at its first step."""
    # The import is here because druks.workflows imports this module.
    from druks.workflows import Workflow

    fields = {}
    if workflow.record:
        fields = {field.name: field for field in records[workflow.record].fields}

    async def run_multistep(self, **inputs) -> None:
        for step in self.steps:
            raise FatalError(
                f"The step '{step.name}' of the workflow '{self.kind}' did not run. "
                "Druks cannot run a step of a manifest file yet."
            )

    # Druks reads the inputs of a workflow from the signature of its body.
    parameters = [inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    for entry in workflow.inputs:
        # An input with only a name takes the type of the field with that name.
        declared = entry if entry.type or entry.fields else fields[entry.name]
        python_type = value_type(declared, records)
        parameters.append(
            inspect.Parameter(
                entry.name,
                inspect.Parameter.KEYWORD_ONLY,
                annotation=python_type | None if entry.optional else python_type,
                default=entry.default if entry.optional else inspect.Parameter.empty,
            )
        )
    run_multistep.__signature__ = inspect.Signature(parameters)
    run_multistep.__annotations__ = {
        parameter.name: parameter.annotation for parameter in parameters[1:]
    }
    type(
        workflow.name,
        (Workflow,),
        {
            **attributes,
            "kind": workflow.name,
            "steps": workflow.steps,
            "run_multistep": run_multistep,
        },
    )


def load_app(name: str) -> type[App]:
    """Load one installed app without the web app: resolve its entry point,
    register its tables, and import its capability modules so its workflows,
    routes, subscribers, and webhooks self-register. Returns the ``App``
    class, with every surface then enumerable off it (``workflows()``,
    ``routers()``, ``capability_modules()``, ``settings_model``,
    ``migrations_dir()``). The load path used by the CLI, tests, and evals —
    no FastAPI, nothing mounted.

    Fails loudly and by name: an uninstalled package raises ``AppNotFound``;
    an entry point that doesn't resolve to an ``App`` raises
    ``MalformedApp``; the app's own code raising on import raises
    ``AppImportError``; a declared subject that fails the read-side contract
    raises ``AppSubjectContractError``; a page table a request could not
    resolve raises ``PageRouteError``."""
    app = resolve_app(name)
    try:
        import_app_models(app)
        app.discover()
    except Exception as error:
        raise exceptions.AppImportError(f"app {name!r} failed to import: {error}") from error
    # Outside the try: a contract break is not an import error.
    app.subjects()
    app.navigation_pages()
    app.operations()
    return app


def resolve_app(name: str) -> type[App]:
    """The single installed app named ``name``, loaded to its ``App``
    class. Entry points are listed, not imported, so an unknown name fails before
    any app code runs."""
    matches = [e for e in entry_points(group=_GROUP) if e.name == name]
    if not matches:
        raise exceptions.AppNotFound(f"no installed app named {name!r} — install its package first")
    if len(matches) > 1:
        # Two installed distributions register the same entry-point key — the name
        # keys the /api, settings, and migration namespaces, so this is a broken
        # install. Caught from metadata alone, without importing anything.
        raise exceptions.MalformedApp(
            f"app {name!r} is declared by {len(matches)} installed packages "
            f"({', '.join(e.value for e in matches)}) — uninstall all but one"
        )
    app = _load_entry(matches[0])
    # The entry-point key must equal the class's ``name`` — the key scopes the
    # /api, settings, and migration namespaces, which is what lets the
    # duplicate-key check above stand in for a duplicate-name check without
    # importing sibling apps.
    if app.name != name:
        raise exceptions.MalformedApp(
            f"app {name!r} entry point resolves to an App named "
            f"{app.name!r} — the entry-point name must match App.name"
        )
    return app


def _load_entry(entry: "EntryPoint") -> type[App]:
    """Resolve one entry point to its ``App`` class, distinguishing a
    packaging mistake from the app's own code failing on import. A missing
    target module or attribute is ``MalformedApp`` (bad metadata); the
    target module existing but raising on import is ``AppImportError`` (the
    app's code) — the two the caller's taxonomy must tell apart."""
    try:
        module = importlib.import_module(entry.module)
    except ModuleNotFoundError as error:
        if error.name == entry.module or entry.module.startswith(f"{error.name}."):
            raise exceptions.MalformedApp(
                f"entry point {entry.value!r} points at a module that isn't installed: {error}"
            ) from error
        # A dependency the entry module imports is missing — its code ran and failed.
        raise exceptions.AppImportError(
            f"app entry module {entry.module!r} failed to import: {error}"
        ) from error
    except Exception as error:
        raise exceptions.AppImportError(
            f"app entry module {entry.module!r} failed to import: {error}"
        ) from error

    app = module
    for attribute in filter(None, (entry.attr or "").split(".")):
        try:
            app = getattr(app, attribute)
        except AttributeError as error:
            raise exceptions.MalformedApp(
                f"entry point {entry.value!r} names {attribute!r}, which its module doesn't define"
            ) from error
    if not (isinstance(app, type) and issubclass(app, App)):
        raise exceptions.MalformedApp(f"entry point {entry.value!r} is not an App")
    return app


def _tables_declared_in(package: str) -> set[str]:
    # A table belongs to whoever declared its model, not to whoever happened to import
    # it first: an app entry module pulls its own models in, and a sibling's.
    return {
        mapper.local_table.name
        for mapper in models.Base.registry.mappers
        if mapper.class_.__module__.startswith(f"{package}.") and mapper.local_table is not None
    }


def import_app_models(only: type[App] | None = None) -> None:
    """Import apps' ``<package>.models`` so their tables register on the shared
    metadata before ``create_all`` or autogenerate. Defaults to every installed
    app (boot, migrations); pass ``only`` to register a single app's tables
    for a headless load. A separately-shipped app's tables must carry its
    ``<name>_`` prefix — the platform scopes its migrations by that prefix, so an
    unprefixed table would be invisible to them and fails the load instead. Builtin
    apps are exempt: their schema is core's."""
    selected = [only] if only else registry.iter_apps()
    for app in selected:
        name = f"{app.package}.models"
        if not importlib.util.find_spec(name):
            continue
        importlib.import_module(name)
        misnamed = sorted(
            table
            for table in _tables_declared_in(app.package)
            if not table.startswith(app.table_prefix)
        )
        if misnamed and app.prefix_tables and not app.builtin:
            raise ValueError(
                f"app {app.name!r} tables must start with {app.table_prefix!r}: {misnamed}"
            )


def mount(api: "FastAPI", app: type[App], modules: list["ModuleType"]) -> None:
    """Mount one discovered app under ``/api/<name>`` and ``/app/<name>``.
    The prefix and the identity gate are the loader's — no app hook can
    override them."""
    # Local, matching get_routers: the loader stays importable headlessly.
    from fastapi import Depends

    from druks.accounts.dependencies import current_account
    from druks.chat.dependencies import current_conversation
    from druks.teams.dependencies import require_app_access

    prefix = f"/api/{app.name}"
    for router in app.get_routers(modules):
        api.include_router(
            router,
            prefix=prefix,
            tags=[app.name],
            dependencies=[
                Depends(current_account),
                Depends(current_conversation),
                Depends(require_app_access(app)),
            ],
        )
    dist = app.frontend_dist()
    if dist:
        # /app, not /api: unknown /api/* paths stay JSON 404s.
        api.frontend(f"/app/{app.name}", directory=dist)


def load(api: "FastAPI") -> None:
    """API boot: for each app — discover, validate subjects and pages, mount."""
    # The table-prefix check runs here, not just in makemigrations — an author
    # who hand-writes migrations still can't boot with an unprefixed table.
    import_app_models()
    for app in registry.iter_apps():
        modules = app.discover()
        app.subjects()
        app.navigation_pages()
        app.operations()
        mount(api, app, modules)
