from dataclasses import dataclass
from typing import ClassVar

import pydantic

from druks import registry
from druks.services import Service
from druks.workflows import Subject

from . import spec


@dataclass(frozen=True)
class EmptyNeed:
    """An entry of the ``needs`` of a workflow that has no value: ``field``, of the row of
    ``record`` with the id ``row_id``. An input that the start did not give has no row."""

    path: str
    field: spec.Entry
    record: spec.Record | None = None
    row_id: int | None = None

    def get_label(self) -> str:
        label = f"the {self.field.get_label()}"
        if self.record:
            label += f" of the {self.record.get_label()}"
        return label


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
