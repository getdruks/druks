"""What the check of each part of a manifest file shares."""

import graphlib
from abc import ABC, abstractmethod
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from croniter import CroniterBadDateError, croniter

from druks.manifests import spec
from druks.manifests.exceptions import Refusal

if TYPE_CHECKING:
    from .installation import Installation
    from .workflow import WorkflowCheck


def find_circle(graph: dict) -> list[str]:
    """One circle of ``graph``, which holds for each name the names that come before it.
    Each name of the circle comes before the next one, and the last is the first. It is
    empty when the graph has no circle."""
    try:
        graphlib.TopologicalSorter(graph).prepare()
    except graphlib.CycleError as error:
        return error.args[1]
    return []


class Check:
    """The check of one part of a manifest file, which ``parent`` holds at ``place``. ``file``
    is the check of the whole file. ``key`` is the place of the part in the file, such as
    ``workflows.0``, and is empty for the file itself.

    Each method ``check_<rule>`` yields a refusal for each thing that is wrong, and
    each subclass yields them in the order in which an author reads them."""

    def __init__(self, parent: "Check", place: str = "") -> None:
        self.file = parent.file
        self.key = parent.get_key(place)
        self.installation = parent.installation
        self.records = parent.records

    def get_key(self, place: str) -> str:
        """The place in the file of ``place``, a place inside this part."""
        return f"{self.key}.{place}" if self.key and place else self.key or place

    def refuse(self, place: str, reason: str) -> Refusal:
        """The refusal of what is at ``place`` inside this part. An empty place is the part
        itself."""
        return Refusal(reason, key=self.get_key(place), path=self.file.path)

    def check_stored_field(
        self, record: spec.Record | None, name: str, place: str, *, is_write: bool = False
    ) -> Iterator[Refusal]:
        """Refuse ``name``, a field of ``record`` or a path through its links and its lists,
        when it names a counted field. A workflow and an event read and write only what a
        table holds. A step cannot write the guest field."""
        for part in name.split("."):
            field = record and record.fields_by_name.get(part)
            if not field:
                break
            if field.is_counted:
                yield self.refuse(
                    place,
                    f"Druks counts '{name}' only on a page. Name a field that a table holds.",
                )
            if is_write and field.type == "guest":
                yield self.refuse(
                    place,
                    f"A step cannot write the guest field '{name}'. Remove it from the output.",
                )
            record = self.records.get(field.type)

    def check_date(self, cron: str) -> Iterator[Refusal]:
        """``cron``, the ``onSchedule`` of the part, names a date that exists. '0 9 30 2 *' is
        a cron, and no February has a day 30."""
        try:
            croniter(cron).get_next(datetime)
        except CroniterBadDateError:
            yield self.refuse(
                "runs.onSchedule",
                f"'{cron}' never comes due. Write a date that exists, such as '0 9 28 2 *'.",
            )

    def check_access_name(self, slug: str, name: str) -> Iterator[Refusal]:
        """``name`` is what an entry of ``access`` writes after the service ``slug``, or
        empty for the service alone. A service that gives names takes one of them."""
        service_names = self.installation.access_names[slug]
        listed = f"Its names are: {', '.join(sorted(service_names))}."
        if name and name not in service_names:
            yield self.refuse(
                "access",
                f"The service '{slug}' has no access named '{name}'. "
                + (listed if service_names else f"It gives no names. Write only '{slug}'."),
            )
        elif service_names and not name:
            yield self.refuse(
                "access",
                f"'{slug}' alone names no access, so the token would permit each thing "
                f"that the sign-in grants. Write a dot and a name after it. {listed}",
            )


class FileCheck(Check, ABC):
    """The check of one file of ``installation``. Each type of file has a class."""

    def __init__(self, installation: "Installation", path: Path, manifest: spec.Manifest) -> None:
        self.file = self
        self.key = ""
        self.installation = installation
        self.path = path
        self.manifest = manifest
        self.records = manifest.records_by_name
        self.instructions = manifest.instructions_by_name

    def list_refusals(self) -> Iterator[Refusal]:
        yield from self.check_name()
        yield from self.check_contents()

    def check_name(self) -> Iterator[Refusal]:
        name = self.manifest.name
        holder = self.installation.holders[name]
        if holder != self.path:
            yield self.refuse(
                "name",
                f"The name '{name}' is taken by {holder}. An installation "
                "has one part of each name. Give this one another name.",
            )

    @abstractmethod
    def check_contents(self) -> Iterator[Refusal]:
        """What only a file of this kind can have wrong."""

    def list_starters(self) -> dict[str, set[str]]:
        """What starts each workflow of an App file, as ``Installation.start_circle`` reads it."""
        return {}


class WorkflowPartCheck(Check):
    """The check of a part of the workflow that ``workflow_check`` checks."""

    def __init__(self, workflow_check: "WorkflowCheck", place: str = "") -> None:
        super().__init__(workflow_check, place)
        self.workflow_check = workflow_check
        self.workflow = workflow_check.workflow
        self.runs = self.workflow.runs
        self.record = workflow_check.record
        self.fields = workflow_check.fields
