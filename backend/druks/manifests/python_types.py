from typing import Annotated, Literal

import pydantic

from . import spec
from .contracts import ManifestOutput


def create_model(
    name: str, values: dict[str, tuple], base: type[pydantic.BaseModel]
) -> type[pydantic.BaseModel]:
    """``values`` maps each name that the author gave to ``(type, default)``."""
    return pydantic.create_model(
        name,
        __base__=base,
        # The name of an author is only an alias, so it is never an attribute of a class.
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
    """What ``needs`` reads as empty. Unlike ``is_empty``, false is empty too."""
    # The number 0 is a value.
    return not value and type(value) not in (int, float)


def get_line(error: Exception) -> str:
    return " ".join(str(error).splitlines())


def get_reasons(error: pydantic.ValidationError) -> str:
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
    """``is_answer`` types the value as a step or an agent answers it. ``is_partial`` types a
    row of a ``many`` entry as a step prints it: the row holds its key, and can hold any
    other field. With ``writes``, a row of a listed record holds only its key and those
    fields."""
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
                # Druks fills the field, but a script can print it back.
                if is_partial and field_type.printed_type:
                    values[field.name] = (field_type.printed_type, None)
                continue
            column = value_type(field, records, is_answer=is_answer, is_partial=is_partial)
            if field.is_required:
                values[field.name] = (column, ...)
            elif is_listed and is_partial:
                values[field.name] = (column | None, None)
            else:
                # No default: the strict schema of an agent must list each field as required.
                values[field.name] = (column | None, ...)
        python_type = create_model(entry.name, values, ManifestOutput)
    elif entry.choices:
        python_type = Literal[tuple(entry.choices)]
    else:
        python_type = entry.get_type(records).get_value_type(is_answer=is_answer)
    if entry.many:
        python_type = Annotated[list[python_type], pydantic.Field(max_length=entry.max_items)]
    return python_type
