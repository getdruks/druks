"""The shape of the five kinds of manifest file: App, Workflow, Step, Service and
Watcher. A model decides only what one file can decide by itself. It does not resolve
a name that points to another part."""

import re
from typing import Annotated, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    JsonValue,
    SecretStr,
    create_model,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError


def named(pattern: str, fix: str) -> AfterValidator:
    def check(name: str) -> str:
        if not re.fullmatch(pattern, name):
            raise PydanticCustomError("name", "'{name}' {fix}", {"name": name, "fix": fix})
        return name

    return AfterValidator(check)


def at_least(least: int) -> AfterValidator:
    def check(limit: int) -> int:
        if limit < least:
            raise PydanticCustomError(
                "limit",
                "The limit {limit} is below {least}. Give {least} or more, or remove the limit.",
                {"limit": limit, "least": least},
            )
        return limit

    return AfterValidator(check)


def refuse_a_name_twice(parts: list) -> list:
    names = [part.name for part in parts]
    for name in names:
        if names.count(name) > 1:
            raise PydanticCustomError(
                "name_twice",
                "The name '{name}' is here twice. Give one of the two another name.",
                {"name": name},
            )
    return parts


def make_label(name: str) -> str:
    """The label that Druks shows for ``name`` when the file gives none: ``compared_at``
    is "Compared at", and the Workflow file ``osv-scan`` is "Osv scan"."""
    words = name.replace("_", " ").replace("-", " ")
    return words[:1].upper() + words[1:]


TYPES = ("text", "markdown", "number", "boolean", "time", "slug", "repository")
# What Druks gives each run under ``workflow``, beside its inputs and its outputs.
FACTS = {"started_at", "since"}
# A type can name a record, so the two names have one pattern.
RECORD_NAME = r"[A-Za-z][A-Za-z0-9_]*"
# A repository of GitHub: the characters that GitHub allows in an owner and in a name.
REPOSITORY = r"[A-Za-z0-9_-]+/[A-Za-z0-9._-]+"
TypeName = Annotated[
    str,
    named(
        RECORD_NAME,
        f"is not a type. Use {', '.join(TYPES)}, or the name of a record or a service.",
    ),
]
RecordName = Annotated[
    str,
    named(
        RECORD_NAME,
        "is not the name of a record. Use letters, digits and underscores, and start "
        "with a letter, such as PeerRepo.",
    ),
]
PoolName = Annotated[
    str,
    named(
        r"[a-z][a-z0-9]*(-[a-z0-9]+){2,}",
        "is not a pool name. Use at least three lowercase words with hyphens "
        "between them, such as wrangler-deploy-repo.",
    ),
]
Slug = Annotated[
    str,
    named(
        r"[a-z][a-z0-9_]*",
        "is not a slug. Use lowercase letters, digits and underscores, such as cloudflare.",
    ),
]


def refuse_a_value_of_the_run(name: str) -> str:
    # An ``ask`` step gives ``workflow.answers`` too.
    if name in FACTS | {"answers"}:
        raise PydanticCustomError(
            "reserved_name",
            "An input or an output cannot take the name '{name}'. Druks gives each run "
            "the value workflow.{name}. Give it another name.",
            {"name": name},
        )
    return name


# An input and an output are values of the run under ``workflow``. A field inside
# their ``fields`` is not, so it keeps the plain ``Slug``.
ValueName = Annotated[Slug, AfterValidator(refuse_a_value_of_the_run)]
# Only a top-level package: Python finds a package under another package only after it
# runs the code of the one above, and the check runs no code of an app.
PackageName = Annotated[
    str,
    named(
        r"[A-Za-z_][A-Za-z0-9_]*",
        "is not the name of a top-level package. Name one installed package with no "
        "dot, such as acme_reports.",
    ),
]
Shell = Literal["bash", "python"]
EventFilters = dict[str, dict[str, JsonValue]]


class Part(BaseModel):
    """One part of a manifest file. A key is camelCase, and a part refuses a key that
    the format does not have. A part converts no value: it refuses ``key: "yes"``,
    because the format takes true or false there."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, strict=True)


class Entry(Part):
    """What a field, an input and an output share."""

    name: Slug
    type: TypeName | None = None
    label: str | None = None
    help: str | None = None
    many: bool = False
    choices: list[str] = []
    # A text with no character is no value, and a list with no item is a value.
    max_length: Annotated[int, at_least(1)] | None = None
    max_items: Annotated[int, at_least(0)] | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None

    @property
    def is_typed(self) -> bool:
        """Whether the entry says what it holds, so that it needs no other part of
        that name to give its type."""
        return bool(self.type or self.choices)

    def get_label(self) -> str:
        return self.label or make_label(self.name)


class Field(Entry):
    """A field of a record. A field with ``choices`` needs no ``type``: it holds text."""

    key: bool = False
    editable: bool = False

    @property
    def is_required(self) -> bool:
        return self.key

    @model_validator(mode="after")
    def refuse_no_type(self) -> "Field":
        if not self.is_typed:
            raise PydanticCustomError(
                "no_type",
                "The field '{name}' has no type. Give it a 'type', or 'choices' for a text "
                "with a few values.",
                {"name": self.name},
            )
        return self

    @model_validator(mode="after")
    def refuse_a_key_with_many(self) -> "Field":
        if self.key and self.many:
            raise PydanticCustomError(
                "key_with_many",
                "The field '{name}' has 'key' and 'many'. A key holds one value. Remove "
                "one of the two.",
                {"name": self.name},
            )
        return self

    @field_validator("name")
    @classmethod
    def refuse_a_name_that_druks_keeps(cls, name: str) -> str:
        # Druks shows ``key`` for the row on each screen, run and event, and ``status``
        # is the state of the latest run of the row.
        if name in {"id", "key", "status", "created_at", "updated_at"}:
            raise PydanticCustomError(
                "reserved_name",
                "A field cannot take the name '{name}'. Druks keeps the names id, key, "
                "status, created_at and updated_at for its own values of a record. Give "
                "the field another name.",
                {"name": name},
            )
        return name


class Saves(Part):
    on_event: EventFilters


class Record(Part):
    name: RecordName
    description: str | None = None
    columns: list[str] = []
    fields: Annotated[list[Field], AfterValidator(refuse_a_name_twice)]
    saves: Saves | None = None

    @field_validator("name")
    @classmethod
    def refuse_the_name_of_a_type(cls, name: str) -> str:
        if name in TYPES:
            raise PydanticCustomError(
                "reserved_name",
                "A record cannot take the name '{name}'. It is a type of a field. Give "
                "the record another name.",
                {"name": name},
            )
        return name

    @model_validator(mode="after")
    def refuse_two_keys(self) -> "Record":
        keys = [field.name for field in self.fields if field.key]
        if len(keys) > 1:
            raise PydanticCustomError(
                "two_keys",
                "The fields {names} each have 'key'. A record has at most one key. Keep "
                "one of them.",
                {"names": " and ".join(keys)},
            )
        return self

    @model_validator(mode="after")
    def refuse_two_repositories(self) -> "Record":
        repositories = [field.name for field in self.fields if field.type == "repository"]
        if len(repositories) > 1:
            raise PydanticCustomError(
                "two_repositories",
                "The fields {names} each have the type 'repository'. A record has at "
                "most one. Keep one of them.",
                {"names": " and ".join(repositories)},
            )
        return self


class Value(Entry):
    """What an input and an output share, and each field inside their ``fields``. The
    type is optional, because the format lets an input or an output with only a name
    take the type of another part. A value is required unless it is ``optional``."""

    optional: bool = False
    fields: Annotated[list["Value"], AfterValidator(refuse_a_name_twice)] = []

    @property
    def is_required(self) -> bool:
        return not self.optional

    @property
    def is_typed(self) -> bool:
        return super().is_typed or bool(self.fields)


class Input(Value):
    name: ValueName
    default: JsonValue = None


class Output(Value):
    name: ValueName
    value: str | None = None

    @property
    def is_typed(self) -> bool:
        return super().is_typed or bool(self.value)


Inputs = Annotated[list[Input], AfterValidator(refuse_a_name_twice)]
Outputs = Annotated[list[Output], AfterValidator(refuse_a_name_twice)]


class Instruction(Part):
    """An instruction with ``skills`` and no ``prompt`` gets one fixed prompt: follow the
    skills."""

    name: Slug
    description: str | None = None
    prompt: str | None = None
    skills: list[str] = []
    outputs: Outputs = []

    @model_validator(mode="after")
    def refuse_no_prompt(self) -> "Instruction":
        if not (self.prompt or self.skills):
            raise PydanticCustomError(
                "no_prompt",
                "The instruction has neither 'prompt' nor 'skills'. Add a 'prompt', or "
                "'skills' for the agent to follow.",
            )
        return self


class WorkflowStep(Part):
    name: str
    run: str | None = None
    shell: Shell | None = None
    instruction: str | None = None
    ask: list[str] = []
    uses: str | None = None
    secrets: list[str] = []
    needs: list[str] = []
    outputs: Outputs = []

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "WorkflowStep":
        ways = [way for way in ("run", "instruction", "ask", "uses") if getattr(self, way)]
        if len(ways) > 1:
            raise PydanticCustomError(
                "step_ways",
                "The step has {ways}. A step has one of 'run', 'instruction', 'ask' and "
                "'uses'. Keep one of them.",
                {"ways": " and ".join(f"'{way}'" for way in ways)},
            )
        if not ways and not (self.outputs and all(output.value for output in self.outputs)):
            raise PydanticCustomError(
                "step_ways",
                "The step has none of 'run', 'instruction', 'ask' and 'uses'. Add one "
                "of them, or give each output of the step a 'value'.",
            )
        if self.ask and self.outputs:
            raise PydanticCustomError(
                "ask_with_outputs",
                "The step has 'ask' and 'outputs'. An 'ask' step gives only the answers "
                "of the person, as workflow.answers. Remove 'outputs', or move them to "
                "another step.",
            )
        if self.uses and self.outputs:
            raise PydanticCustomError(
                "uses_with_outputs",
                "The step has 'uses' and 'outputs'. A 'uses' step gives only the outputs "
                "of its Step file. Remove 'outputs', or move them to another step.",
            )
        if self.shell and not self.run:
            raise PydanticCustomError(
                "shell_without_run",
                "The step has 'shell' and no 'run'. Add 'run', or remove 'shell'.",
            )
        if self.secrets and not (self.run or self.instruction):
            raise PydanticCustomError(
                "secrets_without_box",
                "The step has 'secrets' and no box of its own. Only a step with 'run' or "
                "'instruction' takes 'secrets'. Remove 'secrets'.",
            )
        return self


# A run keeps a checkpoint for each step by the name of the step.
Steps = Annotated[list[WorkflowStep], AfterValidator(refuse_a_name_twice)]


class Runs(Part):
    on_record_add: bool = False
    on_record_change: list[str] = []
    on_schedule: str | None = None
    on_workflow_finished: list[str] = []
    on_event: EventFilters = {}
    on_demand: bool = False


class AppWorkflow(Part):
    name: Slug
    record: str | None = None
    # Only a Workflow file has a description. The start action reads both alike.
    description: ClassVar[None] = None
    label: str | None = None
    runs: Runs = Runs()
    needs: list[str] = []
    inputs: Inputs = []
    outputs: Outputs = []
    steps: Steps

    @model_validator(mode="after")
    def refuse_a_start_that_cannot_happen(self) -> "AppWorkflow":
        if self.label and not self.runs.on_demand:
            raise PydanticCustomError(
                "label_without_on_demand",
                "The workflow has 'label' and no 'onDemand'. 'label' is the text of "
                "the Start button. Add 'onDemand: true' to 'runs', or remove 'label'.",
            )
        if self.runs.on_record_add and not self.record:
            raise PydanticCustomError(
                "on_record_add_without_record",
                "The workflow runs 'onRecordAdd' and has no 'record'. Add 'record', "
                "or remove 'onRecordAdd'.",
            )
        if self.runs.on_record_change and not self.record:
            raise PydanticCustomError(
                "on_record_change_without_record",
                "The workflow runs 'onRecordChange' and has no 'record'. A change starts "
                "a run on a row. Add 'record', or remove 'onRecordChange'.",
            )
        return self

    @model_validator(mode="after")
    def refuse_an_ask_step_without_a_record(self) -> "AppWorkflow":
        for step in self.steps:
            if step.ask and not self.record:
                raise PydanticCustomError(
                    "ask_without_record",
                    "The step '{step}' asks a person, and the workflow has no 'record' "
                    "to show the question on. Add 'record', or remove 'ask'.",
                    {"step": step.name},
                )
        return self


def list_typed_values(workflow, records, instructions, step_files) -> list[Entry]:
    """What gives a type to an output with only a name in ``workflow``: each field of its
    record, and each typed output of the workflow, of its steps, of their instructions
    and of their Step files. ``records``, ``instructions`` and ``step_files`` hold those
    parts by name."""
    givers = [*(records[workflow.record].fields if workflow.record else []), *workflow.outputs]
    for step in workflow.steps:
        givers += step.outputs
        if step.instruction in instructions:
            givers += instructions[step.instruction].outputs
        if step.uses in step_files:
            givers += step_files[step.uses].outputs
    return [giver for giver in givers if giver.is_typed]


def holds_a_sign_in(record: "Record", records: dict[str, "Record"]) -> bool:
    """Whether a row of ``record`` holds a sign-in: its key is typed with a service. The
    check refuses each other field typed with a service, so the key is the only one."""
    return any(
        field.key and field.type and field.type not in TYPES and field.type not in records
        for field in record.fields
    )


def find_declaration(entry: Entry, givers: list[Entry]) -> Entry | None:
    """The part that gives the type of ``entry``: the entry itself when it is typed,
    or else the first of ``givers`` with its name. An entry with only a name takes its
    type, choices, ``many`` and limits from that part. It is None when no part gives
    the type."""
    if entry.is_typed:
        return entry
    return next((giver for giver in givers if giver.name == entry.name), None)


def find_asked(
    name: str, workflow, records: dict[str, "Record"], givers: list[Entry]
) -> Entry | None:
    """The part that gives the type of the value that ``name`` of an ``ask`` names: one
    of ``givers`` or an input of ``workflow`` with that name, or else, for a name with a
    dot, the field that the name reaches through a link of the record to one row. It is
    None when no part gives the type."""
    path = name.split(".")
    if len(path) == 1:
        return next(
            (
                entry
                for entry in [*givers, *workflow.inputs]
                if entry.name == name and entry.is_typed
            ),
            None,
        )
    record = records.get(workflow.record)
    field = None
    for part in path:
        field = next(
            (each for each in (record.fields if record else []) if each.name == part), None
        )
        # A ``many`` field holds rows, and a step reads no field through them.
        record = records.get(field.type) if field and not field.many else None
    return field


def get_asked_form(declaration: Entry, records: dict[str, "Record"]) -> str:
    """How an ``ask`` step shows a value of the type of ``declaration``. Each item of a
    ``many`` text is one of the ``questions``. Each other value is context: ``rows`` of a
    record or of ``fields``, a ``markdown`` or a ``text``. It is empty for a type that
    an ``ask`` step cannot show."""
    fields = getattr(declaration, "fields", [])
    # An entry with only ``choices`` holds text.
    holds_text = declaration.type == "text" or not (declaration.type or fields)
    if declaration.many:
        if declaration.type in records or fields:
            return "rows"
        return "questions" if holds_text else ""
    if declaration.type == "markdown":
        return "markdown"
    return "text" if holds_text else ""


def list_declarations(
    output, instruction, workflows, records, instructions, step_files
) -> list[Entry]:
    """The parts that give the type of ``output`` of ``instruction``: the output itself
    when it is typed, or else the part with its name in each of ``workflows`` that has
    a step with the instruction. A contract has one type for each output, so the
    check refuses parts that differ."""
    if output.is_typed:
        return [output]
    return [
        declaration
        for workflow in workflows
        if any(step.instruction == instruction.name for step in workflow.steps)
        and (
            declaration := find_declaration(
                output, list_typed_values(workflow, records, instructions, step_files)
            )
        )
    ]


class Manifest(Part):
    api_version: Literal["druks/v1"]


class App(Manifest):
    kind: Literal["App"]
    name: Slug
    version: str | None = None
    icon: str | None = None
    description: str | None = None
    records: list[Record] = []
    instructions: list[Instruction] = []
    workflows: list[AppWorkflow] = []
    python: PackageName | None = None


class Workflow(Manifest):
    kind: Literal["Workflow"]
    name: PoolName
    # A Workflow file keeps nothing between two starts. The loader reads it like a
    # workflow of an App file that names no record.
    record: ClassVar[None] = None
    # Only a workflow of an App file has a label. A form of a page reads both alike.
    label: ClassVar[None] = None
    description: str | None = None
    runs: Runs = Runs()
    needs: list[str] = []
    inputs: Inputs = []
    outputs: Outputs = []
    instructions: list[Instruction] = []
    steps: Steps

    @model_validator(mode="after")
    def refuse_a_start_on_a_record(self) -> "Workflow":
        if self.runs.on_record_add:
            raise PydanticCustomError(
                "on_record_add_without_record",
                "The workflow runs 'onRecordAdd', and a Workflow file has no record. "
                "Remove 'onRecordAdd', or move the workflow into the App file that "
                "owns the record.",
            )
        if self.runs.on_record_change:
            raise PydanticCustomError(
                "on_record_change_without_record",
                "The workflow runs 'onRecordChange', and a Workflow file has no record. "
                "Remove 'onRecordChange', or move the workflow into the App file that "
                "owns the record.",
            )
        return self

    @model_validator(mode="after")
    def refuse_a_schedule(self) -> "Workflow":
        if self.runs.on_schedule:
            raise PydanticCustomError(
                "on_schedule_in_workflow_file",
                "The workflow runs 'onSchedule', and a Workflow file belongs to no app. "
                "Its runs would start as the default account for each person, and no "
                "screen lists or pauses its schedule. Remove 'onSchedule', or move the "
                "workflow into an App file.",
            )
        return self

    @model_validator(mode="after")
    def refuse_an_ask_step(self) -> "Workflow":
        for step in self.steps:
            if step.ask:
                raise PydanticCustomError(
                    "ask_without_record",
                    "The step '{step}' asks a person, and a Workflow file has no record "
                    "to show the question on. Remove 'ask', or move the workflow into "
                    "the App file that owns the record.",
                    {"step": step.name},
                )
        return self


class Step(Manifest):
    kind: Literal["Step"]
    name: PoolName
    description: str | None = None
    inputs: Inputs = []
    outputs: Outputs = []
    secrets: list[str] = []
    run: str | None = None
    shell: Shell | None = None
    prompt: str | None = None
    skills: list[str] = []

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "Step":
        if bool(self.run) == bool(self.prompt):
            raise PydanticCustomError(
                "step_ways",
                "A Step file has one of 'run' and 'prompt'. Keep exactly one of them.",
            )
        if self.shell and not self.run:
            raise PydanticCustomError(
                "shell_without_run",
                "The step has 'shell' and no 'run'. Add 'run', or remove 'shell'.",
            )
        return self


class CardField(Part):
    name: Slug
    label: str | None = None
    help: str | None = None

    @field_validator("name")
    @classmethod
    def refuse_a_name_of_a_model(cls, name: str) -> str:
        # Each secret and each fact is one field of the Settings model of the service.
        try:
            create_model("Settings", **{name: (SecretStr, ...)})
        except (TypeError, ValueError) as error:
            raise PydanticCustomError(
                "card_field_name",
                "A pydantic model cannot take '{name}' as a field. Give it another name.",
                {"name": name},
            ) from error
        return name


class Service(Manifest):
    kind: Literal["Service"]
    name: Slug
    description: str | None = None
    host: str
    secrets: Annotated[list[CardField], AfterValidator(refuse_a_name_twice)]
    # The fields of the card that are not secrets, such as the id of an account.
    facts: Annotated[list[CardField], AfterValidator(refuse_a_name_twice)] = []

    @field_validator("secrets")
    @classmethod
    def refuse_no_secret(cls, secrets: list[CardField]) -> list[CardField]:
        if secrets:
            return secrets
        raise PydanticCustomError(
            "no_secret",
            "A Service file has no secret, so its card has nothing to paste. Add a secret.",
        )

    @model_validator(mode="after")
    def refuse_a_name_in_both_lists(self) -> "Service":
        refuse_a_name_twice([*self.secrets, *self.facts])
        return self


class WatcherRuns(Part):
    on_schedule: str


class Emits(Part):
    name: str
    fields: list[Slug] = []

    @field_validator("fields")
    @classmethod
    def refuse_a_word_of_the_event(cls, fields: list[str]) -> list[str]:
        # A webhook nests its body in ``payload``, and the event of a sign-in names the
        # sign-in in ``sign_in``, at the top of the event.
        if taken := [name for name in fields if name in ("payload", "sign_in")]:
            raise PydanticCustomError(
                "reserved_name",
                "A field of an event cannot take the name '{name}'. Druks gives each event "
                "the names payload and sign_in. Give the field another name.",
                {"name": taken[0]},
            )
        return fields


class Watcher(Manifest):
    kind: Literal["Watcher"]
    name: PoolName
    description: str | None = None
    watches: str
    runs: WatcherRuns
    emits: Emits
    run: str
    shell: Shell | None = None
