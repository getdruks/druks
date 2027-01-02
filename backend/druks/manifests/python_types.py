"""The Python types of the values of a manifest file: a field, an input and an output. Also
what Druks says of a value: whether it is empty, and why it does not fit its type."""

from typing import Annotated, Literal

import pydantic

from . import spec
from .contracts import ManifestOutput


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


def is_empty(value) -> bool:
    # False and 0 are values.
    # ast-grep-ignore: rule-2
    return value is None or value in ("", [])


def is_empty_need(value) -> bool:
    """Whether a ``needs`` reads ``value`` as empty: no value, an empty text, an empty
    list or false. The number 0 is a value."""
    return not value and type(value) not in (int, float)


def get_line(error: Exception) -> str:
    """The text of ``error`` on one line, as a feed and the log take it."""
    return " ".join(str(error).splitlines())


def get_reasons(error: pydantic.ValidationError) -> str:
    """Why an answer does not fit its type, each reason with the name of its value."""
    reasons = []
    for detail in error.errors():
        place = ".".join(map(str, detail["loc"]))
        reason = detail["msg"].removesuffix(".")
        reasons.append(f"{place}: {reason}" if place else reason)
    return "; ".join(reasons)


def value_type(
    entry: spec.Entry,
    records: dict[str, spec.Record],
    *,
    is_answer: bool = False,
    is_partial: bool = False,
    writes: list[str] | None = None,
):
    """The type of a value of a field, an input or an output, with its choices and
    its limits. ``Entry.get_type`` types one value, and this adds what ``fields``,
    ``choices`` and ``many`` say. A ``many`` entry typed with a record holds rows of it,
    and each other entry typed with a record holds the key of one row. A body and an input
    give a file by its id. ``is_answer`` types the value as a step or an agent answers it.
    ``is_partial`` types a row of a ``many`` entry as a step prints it. The row holds its
    key and can hold any other field. The contract of an agent has no default, so an agent
    answers each field that Druks does not fill. With ``writes``, a row of a ``many`` entry
    typed with a record holds only its key and the fields that ``writes`` names."""
    fields = entry.fields
    is_listed = entry.lists_rows(records)
    if is_listed:
        fields = records[entry.type].stored_fields
        if writes:
            fields = [field for field in fields if field.key or field.name in writes]
    if fields:
        values = {}
        for field in fields:
            field_type = field.get_type(records)
            if not field_type.is_given:
                if is_partial and field_type.printed_type:
                    values[field.name] = (field_type.printed_type, None)
                continue
            column = value_type(field, records, is_answer=is_answer, is_partial=is_partial)
            if field.is_required:
                values[field.name] = (column, ...)
            elif is_listed and is_partial:
                values[field.name] = (column | None, None)
            else:
                values[field.name] = (column | None, ...)
        python_type = create_model(entry.name, values, ManifestOutput)
    elif entry.choices:
        python_type = Literal[tuple(entry.choices)]
    else:
        python_type = entry.get_type(records).get_value_type(is_answer=is_answer)
    if entry.many:
        python_type = Annotated[list[python_type], pydantic.Field(max_length=entry.max_items)]
    return python_type
