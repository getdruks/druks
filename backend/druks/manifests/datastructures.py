import re
from dataclasses import dataclass
from typing import ClassVar

import pydantic

from druks import registry
from druks.services import Service
from druks.workflows import Subject

from . import spec


@dataclass(frozen=True)
class BodyEntry:
    """One value of the body of an add, an edit or a start. ``declaration`` is the part
    that types it: the field of the record that the value fills, or else the input. A
    form of a page shows the same values as the body, with the same names."""

    name: str
    declaration: spec.Field | spec.Value
    label: str
    help: str | None
    is_required: bool
    default: pydantic.JsonValue

    def list_columns(self, records: dict[str, spec.Record]) -> list["BodyEntry"]:
        """One entry for each field of a row, when the value holds rows."""
        return [
            BodyEntry(field.name, field, field.get_label(), field.help, field.is_required, None)
            for field in self.declaration.list_row_columns(records)
        ]

    def holds_rows_in_a_row(self, records: dict[str, spec.Record]) -> bool:
        """Whether a row of the value holds rows of its own. A form cannot give rows inside a
        row."""
        return any(column.list_columns(records) for column in self.list_columns(records))

    def get_help_text(self) -> str:
        """The help of the value, and each of its limits whose numbers the help does not
        name."""
        help_text = self.help or ""
        limits = [
            limit
            for limit in self.declaration.list_limits()
            if not all(number in help_text for number in re.findall(r"[-\d,]+", limit))
        ]
        return " ".join([help_text, *limits]).strip()


class WatchedCard(Subject):
    """The card of a service, which a watcher polls: a service that people do not sign in
    to, or one whose card holds a key in place of a sign-in client. Its
    id is the slug of the service, because a service with no card yet has no vault row,
    and its run must still start and fail."""

    # No app package holds this module, so the class names the app that defines it.
    subject_app: ClassVar[str] = "core"

    @property
    def service(self) -> type[Service]:
        return registry.service_registry.get(self.id)


class NoBox:
    """The ``workspace`` of a prompt that ``try_step`` renders with no box. A read of it
    gives its own name, such as ``<workspace.repo_path>``, because only a box has it."""

    def __getattr__(self, name: str) -> str:
        # Jinja and markupsafe ask an object for dunder names such as ``__html__``.
        if name.startswith("_"):
            raise AttributeError(name)
        return f"<workspace.{name}>"

    def __str__(self) -> str:
        return "<workspace>"
