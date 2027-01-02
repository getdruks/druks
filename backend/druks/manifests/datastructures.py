import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Self

import pydantic

from druks import registry
from druks.durable.datastructures import Subject
from druks.services import Service

from . import spec

if TYPE_CHECKING:
    from .models import RecordRow


@dataclass(frozen=True)
class BodyEntry:
    """One value of the body of an add, an edit or a start, and of the form of a page that
    shows it. ``declaration`` types it: the field of the record that the value fills, or
    else the input."""

    name: str
    declaration: spec.Field | spec.Value
    label: str
    help: str | None
    is_required: bool
    default: pydantic.JsonValue

    @classmethod
    def list_for_add(cls, manifest: spec.App, record: spec.Record) -> list[Self]:
        """In the order of the body: the title or the key of ``record``, then the inputs of
        the workflows that run ``onRecordAdd`` on it."""
        key = record.key_field
        inputs = [
            entry for workflow in manifest.list_add_workflows(record) for entry in workflow.inputs
        ]
        fields = record.fields_by_name
        entries = []
        if field := record.naming_field:
            entries.append(cls(field.name, field, field.get_label(), field.help, True, None))
        for entry in inputs:
            if any(each.name == entry.name for each in entries):
                continue
            declaration = fields.get(entry.name, entry)
            # With a title, Druks makes the key from it.
            if declaration is key:
                continue
            # An add makes one row, so it takes no rows of a record.
            if declaration.lists_rows(manifest.records_by_name):
                continue
            same_name = [other for other in inputs if other.name == entry.name]
            default = next((other.default for other in same_name if other.has_default), None)
            entries.append(
                cls(
                    name=entry.name,
                    declaration=declaration,
                    label=entry.label or declaration.get_label(),
                    help=entry.help or declaration.help,
                    is_required=not all(other.optional for other in same_name),
                    default=default,
                )
            )
        return entries

    @classmethod
    def list_for_edit(cls, record: spec.Record, records: dict[str, spec.Record]) -> list[Self]:
        """Only a key is required."""
        return [
            cls(field.name, field, field.get_label(), field.help, field.key, None)
            for field in record.list_edit_fields(records)
        ]

    @classmethod
    def list_for_start(
        cls, workflow: spec.WorkflowPart, records: dict[str, spec.Record]
    ) -> list[Self]:
        fields = records[workflow.record].fields_by_name if workflow.record else {}
        declarations = workflow.list_input_declarations(records)
        entries = []
        for entry in workflow.inputs:
            declaration = declarations[entry.name]
            # The row has the field of this name, so a start needs no value for it, and a
            # ``default`` would not be the value of the row.
            is_field = entry.name in fields
            entries.append(
                cls(
                    name=entry.name,
                    declaration=declaration,
                    label=entry.label or declaration.get_label(),
                    help=entry.help or declaration.help,
                    is_required=not (entry.optional or is_field),
                    default=None if is_field else entry.default,
                )
            )
        return entries

    def list_columns(self, records: dict[str, spec.Record]) -> list["BodyEntry"]:
        """Empty when the value holds no rows."""
        return [
            BodyEntry(field.name, field, field.get_label(), field.help, field.is_required, None)
            for field in self.declaration.list_row_columns(records)
        ]

    def holds_rows_in_a_row(self, records: dict[str, spec.Record]) -> bool:
        """A form cannot give rows inside a row."""
        return any(column.list_columns(records) for column in self.list_columns(records))

    def get_help_text(self) -> str:
        help_text = self.help or ""
        # A limit whose numbers the help of the author names already would be said twice.
        limits = [
            limit
            for limit in self.declaration.list_limits()
            if not all(number in help_text for number in re.findall(r"[-\d,]+", limit))
        ]
        return " ".join([help_text, *limits]).strip()


class WatchedCard(Subject):
    """The card of a service, which a watcher polls. Its id is the slug of the service: a
    service with no card yet has no vault row, and its run must still start and fail."""

    # No app package holds this module, so the class names the app that defines it.
    subject_app: ClassVar[str] = "core"

    @property
    def service(self) -> type[Service]:
        return registry.service_registry.get(self.id)


class NoBox:
    """The ``workspace`` of a prompt that ``try_step`` renders with no box. A read gives
    its own name, such as ``<workspace.repo_path>``."""

    def __getattr__(self, name: str) -> str:
        # Jinja and markupsafe ask an object for dunder names such as ``__html__``.
        if name.startswith("_"):
            raise AttributeError(name)
        return f"<workspace.{name}>"

    def __str__(self) -> str:
        return "<workspace>"


class Changes(dict[tuple[str, int], set[str]]):
    """The rows that a write changed: for each, by the name of its record and its id, the
    names that match in ``onRecordChange``."""

    def add(self, record: spec.Record, row_id: int, field_names: Iterable[str]) -> None:
        """A row that lists rows changes in the field of that list when one joins or leaves
        it."""
        names = self.setdefault((record.name, row_id), {record.name})
        names.update(f"{record.name}.{name}" for name in field_names)


@dataclass(frozen=True)
class EmptyNeed:
    """An entry of the ``needs`` of a workflow that has no value. ``model`` and ``row_id``
    are None for an input that the start did not give."""

    path: str
    field: spec.Entry
    model: "type[RecordRow] | None" = None
    row_id: int | None = None

    def get_label(self) -> str:
        label = f"the {self.field.get_label()}"
        if self.model:
            label += f" of the {self.model.record.get_label()}"
        return label
