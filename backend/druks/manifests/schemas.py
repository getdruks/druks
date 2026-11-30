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


TYPES = ("text", "markdown", "number", "boolean", "time", "slug", "repository")
TypeName = Annotated[
    str,
    named(
        r"[A-Za-z][A-Za-z0-9_]*",
        f"is not a type. Use {', '.join(TYPES)}, or the name of a record or a service.",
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
Shell = Literal["bash", "python"]
EventFilters = dict[str, dict[str, JsonValue]]


class Part(BaseModel):
    """One part of a manifest file. A key is camelCase, and a part refuses a key that
    the format does not have. A part converts no value: it refuses ``key: "yes"``,
    because the format takes true or false there."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, strict=True)


class Entry(Part):
    """What a field, an input and an output share."""

    name: str
    label: str | None = None
    help: str | None = None
    many: bool = False
    choices: list[str] = []
    max_length: int | None = None
    max_items: int | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None


class Field(Entry):
    type: TypeName
    key: bool = False
    editable: bool = False

    @field_validator("name")
    @classmethod
    def refuse_status(cls, name: str) -> str:
        if name == "status":
            raise PydanticCustomError(
                "reserved_name",
                "A field cannot take the name 'status'. It is the state of the latest "
                "run of a record. Give the field another name.",
            )
        return name


class Saves(Part):
    on_event: EventFilters


class Record(Part):
    name: str
    description: str | None = None
    columns: list[str] = []
    fields: list[Field]
    saves: Saves | None = None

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
    """What an input and an output share. The type is optional, because the format
    lets an input or an output with only a name take the type of another part."""

    name: Slug
    type: TypeName | None = None
    optional: bool = False
    fields: list[Field] = []


class Input(Value):
    default: JsonValue = None


class Output(Value):
    value: str | None = None


class Instruction(Part):
    name: Slug
    description: str | None = None
    prompt: str
    skills: list[str] = []
    outputs: list[Output] = []


class WorkflowStep(Part):
    name: str
    run: str | None = None
    shell: Shell | None = None
    instruction: str | None = None
    person: bool = False
    uses: str | None = None
    shows: list[str] = []
    secrets: list[str] = []
    needs: list[str] = []
    outputs: list[Output] = []

    @model_validator(mode="after")
    def refuse_a_wrong_mix(self) -> "WorkflowStep":
        ways = [way for way in ("run", "instruction", "person", "uses") if getattr(self, way)]
        if len(ways) > 1:
            raise PydanticCustomError(
                "step_ways",
                "The step has {ways}. A step has one of 'run', 'instruction', 'person' "
                "and 'uses'. Keep one of them.",
                {"ways": " and ".join(f"'{way}'" for way in ways)},
            )
        if not ways and not (self.outputs and all(output.value for output in self.outputs)):
            raise PydanticCustomError(
                "step_ways",
                "The step has none of 'run', 'instruction', 'person' and 'uses'. Add "
                "one of them, or give each output of the step a 'value'.",
            )
        if self.shell and not self.run:
            raise PydanticCustomError(
                "shell_without_run",
                "The step has 'shell' and no 'run'. Add 'run', or remove 'shell'.",
            )
        if self.shows and not self.person:
            raise PydanticCustomError(
                "shows_without_person",
                "The step has 'shows' and no 'person'. Add 'person: true', or remove 'shows'.",
            )
        return self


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
    label: str | None = None
    runs: Runs = Runs()
    needs: list[str] = []
    inputs: list[Input] = []
    outputs: list[Output] = []
    steps: list[WorkflowStep]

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
        return self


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
    python: str | None = None


class Workflow(Manifest):
    kind: Literal["Workflow"]
    name: PoolName
    # A Workflow file keeps nothing between two starts. The loader reads it like a
    # workflow of an App file that names no record.
    record: ClassVar[None] = None
    description: str | None = None
    runs: Runs = Runs()
    needs: list[str] = []
    inputs: list[Input] = []
    outputs: list[Output] = []
    instructions: list[Instruction] = []
    steps: list[WorkflowStep]

    @model_validator(mode="after")
    def refuse_on_record_add(self) -> "Workflow":
        if self.runs.on_record_add:
            raise PydanticCustomError(
                "on_record_add_without_record",
                "The workflow runs 'onRecordAdd', and a Workflow file has no record. "
                "Remove 'onRecordAdd', or move the workflow into the App file that "
                "owns the record.",
            )
        return self

    @model_validator(mode="after")
    def refuse_a_person_step(self) -> "Workflow":
        for step in self.steps:
            if step.person:
                raise PydanticCustomError(
                    "person_without_record",
                    "The step '{step}' asks a person, and a Workflow file has no record "
                    "to show the question on. Remove 'person', or move the workflow into "
                    "the App file that owns the record.",
                    {"step": step.name},
                )
        return self


class Step(Manifest):
    kind: Literal["Step"]
    name: PoolName
    description: str | None = None
    inputs: list[Input] = []
    outputs: list[Output] = []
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


class ServiceSecret(Part):
    name: str
    label: str | None = None
    help: str | None = None


class Service(Manifest):
    kind: Literal["Service"]
    name: Slug
    description: str | None = None
    host: str
    secrets: list[ServiceSecret] = []


class WatcherRuns(Part):
    on_schedule: str


class Emits(Part):
    name: str
    fields: list[str] = []


class Watcher(Manifest):
    kind: Literal["Watcher"]
    name: PoolName
    description: str | None = None
    watches: str
    runs: WatcherRuns
    emits: Emits
    run: str
    shell: Shell | None = None
