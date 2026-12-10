"""The Python types of the values of a manifest file: a field, an input and an output."""

import math
from datetime import datetime
from typing import Annotated, ClassVar, Literal

import pydantic

from druks.core.services import Github
from druks.core.utils.time import ensure_utc
from druks.workflows import InstructionOutput

from . import schemas

# The length of a value of each type that gives no ``maxLength``.
MAX_LENGTHS = {"markdown": 64_000, "text": 2_000, "repository": 140}
# How a value of each type tells that nothing changed since the version that a run of it
# saved when it finished. A repository changed when its head is another commit.
IS_UNCHANGED = {"repository": Github.is_head}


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


def value_type(entry: schemas.Entry, records: dict[str, schemas.Record]):
    """The type of a value of a field, an input or an output, with its choices and
    its limits. A ``many`` entry typed with a record holds rows of it, and each other
    entry typed with a record holds the key of one row."""
    fields = entry.fields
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
        # A column of numbers holds no Infinity and no NaN that Druks can read back.
        limits = pydantic.Field(ge=entry.minimum, le=entry.maximum, allow_inf_nan=False)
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
