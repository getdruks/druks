"""Make the Python classes of a manifest file: its tables, the contracts of its
instructions, its workflows and its service."""

import importlib.util
import logging
import math
import sys
from datetime import UTC, datetime
from decimal import Decimal
from importlib.machinery import ModuleSpec
from typing import Annotated, ClassVar, Literal

import pydantic
from blinker import signal
from sqlalchemy import ForeignKey, Numeric, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from druks import models, registry
from druks.apps import App
from druks.apps.schemas import Operation
from druks.core.utils.time import ensure_utc
from druks.schedules import routes as schedule_routes
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service
from druks.workflows import Instruction, InstructionOutput, Workflow

from . import actions, pages, schemas, steps, watchers
from .check import is_cron

logger = logging.getLogger(__name__)

# The length of a value of each type that gives no ``maxLength``.
MAX_LENGTHS = {"markdown": 64_000, "text": 2_000, "repository": 140}
# The prompt of an instruction with skills and no prompt.
SKILLS_PROMPT = "Follow the skills {skills}. Give the answer that the schema asks for."


class Number(TypeDecorator):
    """The column of a ``number`` field. It gives a whole number as an int and each
    other number as a float, so 12 stays 12 and 1.5 stays 1.5."""

    impl = Numeric
    cache_ok = True

    def process_result_value(self, value: Decimal | None, dialect: object) -> int | float | None:
        # Zero is a number of the column, so only None means that it is empty.
        # ast-grep-ignore: rule-2
        if value is None:
            return value
        return int(value) if value == value.to_integral_value() else float(value)


class Times(TypeDecorator):
    """The column of a ``many`` field of the type ``time``. Postgres keeps the list as
    JSON, which holds each time as its text in UTC, and Python reads each text back as a
    time. So the list that Druks writes equals the list that it reads."""

    impl = JSONB
    cache_ok = True

    def process_bind_param(self, value: list[datetime] | None, dialect: object) -> list | None:
        return value and [ensure_utc(time).astimezone(UTC).isoformat() for time in value]

    def process_result_value(self, value: list[str] | None, dialect: object) -> list | None:
        return value and [datetime.fromisoformat(time) for time in value]


class ManifestInput(pydantic.BaseModel):
    """The input of a workflow of a manifest file."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True)


class ManifestOutput(InstructionOutput):
    """The answer of an instruction of a manifest file, or a part of it."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True)
    # The name and the title of the ``markdown`` output of an instruction, which Druks
    # keeps as the document of each call.
    document: ClassVar[tuple[str, str] | None] = None

    def to_result(self) -> dict:
        # DBOS keeps a step result with pickle, and pickle cannot find a class that
        # the loader makes. The result is thus plain JSON.
        return self.model_dump(mode="json")

    def to_artifact(self) -> dict[str, str]:
        if self.document:
            name, title = self.document
            content = self.model_dump()[name]
            if content:
                return {"kind": "markdown", "title": title, "content": content}
        return {}


def create_model(
    name: str, values: dict[str, tuple], base: type[pydantic.BaseModel]
) -> type[pydantic.BaseModel]:
    """A model with one field for each of ``values``, a mapping of the name that the
    author gave to ``(type, default)``. Python knows each field as ``value_<position>``,
    and the model reads and writes it by the name of the author, its alias. So a name of
    an author is never an attribute of a Python class."""
    return pydantic.create_model(
        name,
        __base__=base,
        **{
            f"value_{position}": (python_type, pydantic.Field(default, alias=author_name))
            for position, (author_name, (python_type, default)) in enumerate(values.items())
        },
    )


def declare_app(manifest: schemas.App, step_files: dict[str, schemas.Step]) -> None:
    """Make the App class of an App file and register it, with its instructions, its
    tables and its workflows. ``step_files`` holds the Step files of the installation
    by name. The package of the app is the package that ``python`` names, and
    ``App.discover()`` loads its modules. The class keeps the file as ``manifest``. Its
    home page is ``pages.get_home_page``, unless the package declares a page at ``/``, and
    ``pages.discover`` declares the page of a row of each record that a workflow works on.
    ``steps.start_on_event`` receives each event that the ``saves`` of a record names.
    At each start of Druks, ``steps.set_held_timers`` sets the timers of its time fields."""
    package = manifest.python
    if not package:
        # The app has no Python code. Its package is only in memory, so Druks finds no
        # module and no folder under it.
        package = f"druks_manifest_{manifest.name}"
        sys.modules[package] = importlib.util.module_from_spec(
            ModuleSpec(package, None, is_package=True)
        )
    described = manifest.model_dump(include={"name", "icon", "description"}, exclude_none=True)
    # A field or an input typed with a service asks for the scopes that the service
    # names for it.
    typed = [
        *(field.type for record in manifest.records for field in record.fields),
        *(entry.type for workflow in manifest.workflows for entry in workflow.inputs),
    ]
    scoped = {
        service.slug: service.with_scopes(*service.Authentication.get_client().field_scopes)
        for service in registry.service_registry.declared()
        if service.slug in typed
    }
    app = type(
        manifest.name,
        (App,),
        {
            **scoped,
            **described,
            "package": package,
            "has_app_file": True,
            "manifest": manifest,
            "_get_action_routes": classmethod(lambda app: actions.get_routes(app, manifest)),
            "operations": classmethod(list_operations),
            "_get_home_page": classmethod(lambda app: pages.get_home_page(app, manifest)),
            "discover": classmethod(lambda app: pages.discover(app, manifest)),
            "on_startup": classmethod(steps.set_held_timers),
        },
    )
    instructions = declare_instructions(
        manifest.instructions,
        workflows=manifest.workflows,
        records={record.name: record for record in manifest.records},
        step_files=step_files,
    )
    for attribute, instruction in instructions.items():
        instruction.__set_name__(app, attribute)
    # A workflow class finds its app in the registry.
    registry.app_registry.register(app)
    declare_records(app, manifest)
    declare_workflows(app, manifest, step_files)
    for record in manifest.records:
        if record.saves:
            for name in record.saves.on_event:
                signal(name).connect(steps.start_on_event)


def list_operations(app: type[App]) -> dict[str, Operation]:
    """The operations of the App file ``app``, and the pause and the stop of a repeat,
    which its home page and the pages of its rows name."""
    return super(app, app).operations() | schedule_routes.list_operations()


def declare_workflow_file(manifest: schemas.Workflow, step_files: dict[str, schemas.Step]) -> None:
    """Make the workflow and the instructions of a Workflow file, and file them in the
    registries of the installation. They belong to no app."""
    instructions = declare_instructions(
        manifest.instructions, workflows=[manifest], records={}, step_files=step_files
    )
    for name, instruction in instructions.items():
        instruction.register(registry.instruction_registry, f"{manifest.name}.{name}")
    declare_workflow(
        manifest,
        records={},
        workflows=[],
        instructions={instruction.name: instruction for instruction in manifest.instructions},
        step_files=step_files,
        attributes={"app": ""},
    )


def declare_step_file(manifest: schemas.Step) -> None:
    """Make the instruction of a Step file with a ``prompt``, and file it in the registry
    of the installation under the name of the file. It belongs to no app."""
    [instruction] = declare_instructions(
        [manifest], workflows=[], records={}, step_files={}
    ).values()
    instruction.register(registry.instruction_registry, manifest.name)


def declare_watcher(manifest: schemas.Watcher) -> None:
    """Make the ``Workflow`` class of a Watcher file, as ``watchers.declare_body`` says,
    when something takes its event: a ``saves``, an ``onEvent`` or a Python subscriber.
    Else log one line and make nothing. Like the workflow of a Workflow file, it belongs to
    no app, and its kind is the name of the file. Its cron is its ``every``, and its tick
    is its ``dispatch``. The subject of a run is the sign-in that it polls, or the card of
    a service that people do not sign in to. The class keeps the file as ``watcher``:
    ``steps.start_on_event`` reads the ``manifest`` of each workflow."""
    name = manifest.emits.name
    if not watchers.is_taken(name):
        logger.info(
            "Nothing takes the event %s of the watcher %s, so Druks does not run it.",
            name,
            manifest.name,
        )
        return
    service = next(
        each for each in registry.service_registry.declared() if each.slug == manifest.watches
    )
    is_sign_in = service.Authentication.has_sign_in()
    type(
        manifest.name,
        (Workflow,),
        {
            **watchers.declare_body(manifest, service),
            "app": "",
            "kind": manifest.name,
            "subject": watchers.WatchedSignIn if is_sign_in else watchers.WatchedCard,
            "watcher": manifest,
            "every": manifest.runs.on_schedule,
            "_tells_a_failure_once": True,
        },
    )
    registry.event_fields.setdefault(name, set()).update(manifest.emits.fields)


def declare_service(manifest: schemas.Service) -> None:
    """Make the Service class of a Service file. Its card has one secret field for each
    secret of the file, and one text field for each fact. The class is in the module
    ``druks_manifest_<name>``, which is only a name, so the check tells it from a service
    that Python defines."""
    settings = pydantic.create_model(
        "Settings",
        **{
            secret.name: (
                pydantic.SecretStr,
                pydantic.Field(title=secret.label, description=secret.help),
            )
            for secret in manifest.secrets
        },
        **{
            fact.name: (str, pydantic.Field(title=fact.label, description=fact.help))
            for fact in manifest.facts
        },
    )
    type(
        manifest.name,
        (Service,),
        {
            "__module__": f"druks_manifest_{manifest.name}",
            "Settings": settings,
            **manifest.model_dump(include={"host", "description"}, exclude_none=True),
        },
    )


def declare_records(app: type[App], manifest: schemas.App) -> None:
    """Make one table class for each record of an App file, in the module
    ``<package>.manifest``, which is only in memory. A record that a workflow of the
    file works on is a ``StoredSubject``, and each other record is a ``Model``. Each
    field is one column with the name of the field. Python knows the column as
    ``value_<position>``, so a name of an author is never an attribute of the class: a
    row is written and read by name through the table of the class. A ``many`` field
    that lists a record is no column: the listed record links to the row that holds it
    in the column ``_<owner>_id``, a name that no field can take."""
    name = f"{app.package}.manifest"
    module = sys.modules[name] = importlib.util.module_from_spec(ModuleSpec(name, None))
    records = {record.name for record in manifest.records}
    subjects = {workflow.record for workflow in manifest.workflows}
    owners = {}
    for record in manifest.records:
        for field in record.fields:
            if field.many and field.type in records:
                owners.setdefault(field.type, []).append(record.name)
    plain_types = {"number": float, "boolean": bool, "time": datetime}
    services = {service.slug: service for service in registry.service_registry.declared()}
    for record in manifest.records:
        annotations = {}
        attributes = {}
        constraints = []
        if record.name not in subjects:
            annotations["id"] = Mapped[int]
            attributes["id"] = mapped_column(primary_key=True)
        # A listed row belongs to one row of one of the records that list it.
        owner_links = []
        for owner in owners.get(record.name, []):
            owner_link = f"_{models.snake_name(owner)}_id"
            owner_links.append(owner_link)
            annotations[owner_link] = Mapped[int | None]
            attributes[owner_link] = mapped_column(
                ForeignKey(f"{app.table_prefix}{models.snake_name(owner)}.id", ondelete="CASCADE")
            )
        for position, field in enumerate(record.fields):
            if field.many and field.type in records:
                continue
            attribute = f"value_{position}"
            column_type = []
            python_type = plain_types.get(field.type, str)
            if field.many:
                python_type = list
                if field.type == "time":
                    column_type = [Times]
            elif field.type in records:
                python_type = int
                column_type = [
                    ForeignKey(
                        f"{app.table_prefix}{models.snake_name(field.type)}.id", ondelete="SET NULL"
                    )
                ]
            elif field.type in services:
                # A row with a sign-in goes when its sign-in goes.
                column_type = [ForeignKey("vault.id", ondelete="CASCADE")]
            elif field.type == "number":
                column_type = [Number]
            annotations[attribute] = (
                Mapped[python_type] if field.key else Mapped[python_type | None]
            )
            # The key of a listed record is unique only among the rows of one owner row.
            attributes[attribute] = mapped_column(
                field.name, *column_type, unique=field.key and not owner_links
            )
            if field.key and field.type in services:
                # The check makes a field typed with a service the key, so the key names
                # the owner of the row. The row shows itself by the login of the sign-in.
                annotations["sign_in"] = Mapped[VaultSecret]
                attributes["sign_in"] = relationship(lazy="joined")
                attributes["owner_id"] = column_property(
                    select(VaultSecret.account_id)
                    .where(VaultSecret.id == attributes[attribute].column)
                    .scalar_subquery()
                )
                attributes["__str__"] = lambda self, service=services[field.type]: (
                    Connection(service, self.sign_in).names or [self.sign_in.id]
                )[0]
            elif field.key:
                attributes["__str__"] = lambda self, key=attribute: str(getattr(self, key))
                if owner_links:
                    constraints.append(
                        UniqueConstraint(
                            *owner_links, field.name, postgresql_nulls_not_distinct=True
                        )
                    )
        if record.name in subjects:
            attributes["subject_type"] = models.snake_name(record.name)
        # A model of Druks or of a Python app has a CamelCase name, and a relationship
        # finds a model by its class name, so the class takes the name of its app too.
        model = type(
            f"{app.name}_{record.name}",
            (models.StoredSubject if record.name in subjects else models.Model,),
            {
                "__module__": name,
                "__tablename__": f"{app.table_prefix}{models.snake_name(record.name)}",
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
    fields = getattr(entry, "fields", [])
    if entry.many and entry.type in records:
        fields = records[entry.type].fields
    if fields:
        columns = {field.name: value_type(field, records) for field in fields}
        python_type = create_model(
            entry.name,
            {
                field.name: (
                    columns[field.name] if field.is_required else columns[field.name] | None,
                    ...,
                )
                for field in fields
            },
            ManifestOutput,
        )
    elif entry.choices:
        python_type = Literal[tuple(entry.choices)]
    elif entry.type == "number":
        # A limit on the pair of types does not reach the schema that the agent reads.
        # Pydantic refuses a limit such as 1.5 on an int, so the int takes the whole
        # numbers inside the limits. A limit of 0 is a limit, so only None means none.
        whole_limits = pydantic.Field(
            # ast-grep-ignore: rule-2
            ge=None if entry.minimum is None else math.ceil(entry.minimum),
            # ast-grep-ignore: rule-2
            le=None if entry.maximum is None else math.floor(entry.maximum),
        )
        limits = pydantic.Field(ge=entry.minimum, le=entry.maximum)
        python_type = Annotated[int, whole_limits] | Annotated[float, limits]
    elif entry.type == "boolean":
        python_type = bool
    elif entry.type == "time":
        # A time with no offset is UTC, so it equals the time that a row holds.
        python_type = Annotated[datetime, pydantic.AfterValidator(ensure_utc)]
    else:
        max_length = entry.max_length or MAX_LENGTHS.get(entry.type)
        python_type = Annotated[str, pydantic.Field(max_length=max_length)]
        if entry.type == "repository":
            python_type = Annotated[
                python_type,
                schemas.named(
                    schemas.REPOSITORY,
                    "is no repository. Give it as 'owner/name', such as 'acme/site'.",
                ),
            ]
    if entry.many:
        python_type = Annotated[list[python_type], pydantic.Field(max_length=entry.max_items)]
    return python_type


def declare_instructions(
    instructions: list[schemas.Instruction] | list[schemas.Step],
    *,
    workflows: list[schemas.AppWorkflow] | list[schemas.Workflow],
    records: dict[str, schemas.Record],
    step_files: dict[str, schemas.Step],
) -> dict[str, Instruction]:
    """Make one ``Instruction`` for each instruction of a manifest file, and for a Step
    file with a ``prompt``, by its name. Its contract has one field for each output
    that the agent gives. An output with a
    ``value`` is not in the contract, because Druks fills it. A call keeps the
    ``markdown`` output of the contract as its document, under the label of the output,
    or else its name. ``workflows`` and ``records`` are those of the file."""
    named = {instruction.name: instruction for instruction in instructions}
    declarations = {}
    for instruction in instructions:
        answers = {}
        document = None
        for output in instruction.outputs:
            if output.value:
                continue
            declaration = schemas.list_declarations(
                output, instruction, workflows, records, named, step_files
            )[0]
            python_type = value_type(declaration, records)
            answers[output.name] = (python_type | None if output.optional else python_type, ...)
            if declaration.type == "markdown" and not declaration.many:
                document = (output.name, output.label or output.name)
        contract = create_model(f"{instruction.name}_output", answers, ManifestOutput)
        contract.document = document
        declarations[instruction.name] = Instruction(
            contract=contract,
            prompt_text=instruction.prompt
            or SKILLS_PROMPT.format(skills=", ".join(instruction.skills)),
            include_plugins=False,
            include_mcp=False,
            skills=tuple(instruction.skills),
            **instruction.model_dump(include={"description"}, exclude_none=True),
        )
    return declarations


def declare_workflows(
    app: type[App], manifest: schemas.App, step_files: dict[str, schemas.Step]
) -> None:
    """Make one ``Workflow`` class for each workflow of an App file. The module of the
    class is ``<package>.manifest``, so the class finds its app. The subject of a
    workflow is the class of its record."""
    module = f"{app.package}.manifest"
    records = {record.name: record for record in manifest.records}
    instructions = {instruction.name: instruction for instruction in manifest.instructions}
    for workflow in manifest.workflows:
        attributes = {"__module__": module}
        if workflow.record:
            attributes["subject"] = getattr(sys.modules[module], workflow.record)
        declare_workflow(
            workflow,
            records=records,
            workflows=manifest.workflows,
            instructions=instructions,
            step_files=step_files,
            attributes=attributes,
        )


def declare_workflow(
    workflow: schemas.AppWorkflow | schemas.Workflow,
    *,
    records: dict[str, schemas.Record],
    workflows: list[schemas.AppWorkflow],
    instructions: dict[str, schemas.Instruction],
    step_files: dict[str, schemas.Step],
    attributes: dict,
) -> None:
    """Make the ``Workflow`` class of one workflow of a manifest file, with
    ``attributes`` in its body. The class keeps the workflow as ``manifest`` and
    ``records`` by name, which the start action and a finish read. Its input model holds
    the inputs of the file. An
    optional input that a start leaves out is empty: a ``default`` fills only the start
    action. An input named like a field of the record is never required, because the
    row has that field, and the run reads it there. ``workflows`` are the workflows of
    the file, which a change of a row starts. ``instructions`` and ``step_files`` are
    those that the workflow can name, by name. A cron in ``onSchedule`` is the ``every``
    of the class. The tick of a workflow with a record runs its ``dispatch``, which
    ``steps.declare_steps`` gives, and the tick of a workflow with no record is the run.
    ``steps.start_on_event`` receives each event that ``onEvent`` names."""
    fields = records[workflow.record].fields if workflow.record else []
    field_names = {field.name for field in fields}
    inputs = {}
    for entry in workflow.inputs:
        python_type = value_type(schemas.find_declaration(entry, fields), records)
        if entry.optional or entry.name in field_names:
            inputs[entry.name] = (python_type | None, None)
        else:
            inputs[entry.name] = (python_type, ...)
    every = None
    if workflow.runs.on_schedule and is_cron(workflow.runs.on_schedule):
        every = workflow.runs.on_schedule
    type(
        workflow.name,
        (Workflow,),
        {
            **attributes,
            **steps.declare_steps(
                workflow,
                records=records,
                workflows=workflows,
                instructions=instructions,
                step_files=step_files,
                givers=schemas.list_typed_values(workflow, records, instructions, step_files),
            ),
            "kind": workflow.name,
            "manifest": workflow,
            "records": records,
            "_run_input_model": create_model(f"{workflow.name}_input", inputs, ManifestInput),
            "_runs_wait_in_line": bool(workflow.record),
            "every": every,
        },
    )
    for name in workflow.runs.on_event:
        signal(name).connect(steps.start_on_event)
