from dataclasses import dataclass, replace
from typing import Self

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
    declaration: spec.Entry
    label: str
    help: str | None
    is_required: bool
    default: pydantic.JsonValue


@dataclass(frozen=True)
class EventSignIn:
    """The sign-in that the event of a watcher names, as plain values: the app server has no
    sign-ins, so core sends it these. A run can start on it, or on one item of it."""

    id: str
    # How it shows itself.
    key: str
    # The slug of the service.
    service: str
    # The account that signed in.
    owner_id: str
    # The apps and the Workflow files that its person lets run on it.
    apps: list[str]
    # The apps that save the event: those of ``apps`` that its person can use, while the
    # sign-in is live.
    saves_for: list[str]

    def get_item(self, key: str) -> Self:
        """The item of the sign-in with the key ``key``, with the id that
        ``services.Connection`` gives it."""
        return replace(self, id=f"{self.id}/{key}", key=key)


class WatchedCard(Subject):
    """The card of a service, which a watcher polls: a service that people do not sign in
    to, or one whose card holds a key in place of a sign-in client. Its
    id is the slug of the service, because a service with no card yet has no vault row,
    and its run must still start and fail."""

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
