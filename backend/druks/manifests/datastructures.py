from dataclasses import dataclass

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


class WatchedCard(Subject):
    """The card of a service that people do not sign in to, which a watcher polls. Its
    id is the slug of the service, because a service with no card yet has no vault row,
    and its run must still start and fail."""

    @property
    def service(self) -> type[Service]:
        return registry.service_registry.get(self.id)

    async def get_secrets(self) -> dict[str, str]:
        """Each secret field and each fact of the card as the variable
        ``<SLUG>_<FIELD>``, as a step gets them."""
        card = await self.service.get()
        values = {}
        for field in vars(self.service.fields).values():
            value = (card.secrets if field.is_secret else card.identity).get(field.name)
            if value:
                values[field.secret_name.upper()] = value
        return values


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
