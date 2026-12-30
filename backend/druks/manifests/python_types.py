"""The Python types of the values of a manifest file: a field, an input and an output."""

import math
from datetime import datetime
from typing import Annotated, Literal, get_origin

import pydantic

from druks.core.utils.time import ensure_utc
from druks.files import File
from druks.services.github import Github

from . import constants, spec
from .contracts import ManifestOutput, StoredFile

# How a value of each type tells that nothing changed since the version that a run of it
# saved when it finished. A repository changed when its head is another commit.
IS_UNCHANGED = {"repository": Github.is_head}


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


def get_plain_type(annotation):
    """The type of an argument, without what a client adds to it with ``Annotated``."""
    return annotation.__origin__ if get_origin(annotation) is Annotated else annotation


def value_type(
    entry: spec.Entry,
    records: dict[str, spec.Record],
    *,
    is_answer: bool = False,
    is_partial: bool = False,
    writes: list[str] | None = None,
):
    """The type of a value of a field, an input or an output, with its choices and
    its limits. A ``many`` entry typed with a record holds rows of it, and each other
    entry typed with a record holds the key of one row. A body and an input give a file
    by its id. ``is_answer`` types the value as a step or an agent answers it: a file is
    the path of a new file in the box, the value of a stored file that the step read, or
    null, which empties the field. ``is_partial`` types a row of a ``many`` entry as a
    step prints it. The row holds its key and can hold any other field. A script can
    give back an approval as the step read it or empty it with null. Only the write
    can compare it with the approval that the step read. The contract of an agent
    has no default, so an agent answers each field except an approval or a guest. With
    ``writes``, a row of a ``many`` entry typed with a record holds only its key and the
    fields that ``writes`` names."""
    fields = entry.fields
    is_listed = entry.many and entry.type in records
    if is_listed:
        fields = records[entry.type].stored_fields
        if writes:
            fields = [field for field in fields if field.key or field.name in writes]
    if fields:
        values = {}
        for field in fields:
            if field.type == "guest":
                continue
            if field.type == "approval":
                if is_partial:
                    values[field.name] = (pydantic.JsonValue, None)
                continue
            column = value_type(field, records, is_answer=is_answer, is_partial=is_partial)
            if field.is_required:
                values[field.name] = (column, ...)
            elif is_listed and is_partial:
                values[field.name] = (column | None, None)
            else:
                values[field.name] = (column | None, ...)
        python_type = create_model(entry.name, values, ManifestOutput)
    elif entry.type == "approval":
        python_type = type(None)
    elif entry.choices:
        python_type = Literal[tuple(entry.choices)]
    elif entry.type == "number":
        # A limit on the pair of types does not reach the schema that the agent reads.
        # Pydantic refuses a limit such as 1.5 on an int, so the int takes the whole
        # numbers inside the limits. A limit of 0 is a limit, so only None means none.
        minimum = entry.minimum
        # ast-grep-ignore: rule-2
        if minimum is not None:
            minimum = math.ceil(minimum)
        maximum = entry.maximum
        # ast-grep-ignore: rule-2
        if maximum is not None:
            maximum = math.floor(maximum)
        whole_limits = pydantic.Field(ge=minimum, le=maximum)
        # A column of numbers holds no Infinity and no NaN that Druks can read back.
        limits = pydantic.Field(ge=entry.minimum, le=entry.maximum, allow_inf_nan=False)
        python_type = Annotated[int, whole_limits] | Annotated[float, limits]
    elif entry.type == "boolean":
        python_type = bool
    elif entry.type == "time":
        # A time with no offset is UTC, so it equals the time that a row holds.
        python_type = Annotated[datetime, pydantic.AfterValidator(ensure_utc)]
    elif entry.type == "file" and is_answer:
        python_type = (
            Annotated[
                File,
                pydantic.PlainSerializer(lambda file: StoredFile.model_validate(file).model_dump()),
            ]
            | StoredFile
            | None
        )
    else:
        max_length = entry.max_length or constants.MAX_LENGTHS.get(entry.type)
        python_type = Annotated[str, pydantic.Field(max_length=max_length)]
        if entry.type == "repository":
            python_type = Annotated[
                python_type,
                spec.named(
                    constants.REPOSITORY,
                    "is no repository. Give it as 'owner/name', such as 'acme/site'.",
                ),
            ]
    if entry.many:
        python_type = Annotated[list[python_type], pydantic.Field(max_length=entry.max_items)]
    return python_type
