import graphlib
from abc import ABC, abstractmethod
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from croniter import CroniterBadDateError, croniter

from druks.manifests import spec
from druks.manifests.exceptions import Refusal
from druks.registry import ChosenByKey

if TYPE_CHECKING:
    from .installation import Installation
    from .workflow import BaseWorkflowCheck


def find_circle(graph: dict) -> list[str]:
    """One circle of ``graph``, which maps each name to the names that come before it. Each
    name of the circle comes before the next one, and the last is the first. It is empty when
    there is no circle."""
    try:
        graphlib.TopologicalSorter(graph).prepare()
    except graphlib.CycleError as error:
        return error.args[1]
    return []


class Check:
    """The check of one part of a manifest file. ``key`` is the place of the part in the file,
    such as ``workflows.0``, and is empty for the file itself. A subclass yields its refusals
    in the order in which an author reads them."""

    def __init__(self, parent: "Check", place: str = "") -> None:
        self.file = parent.file
        self.key = parent.get_key(place)
        self.installation = parent.installation
        self.records = parent.records

    def get_key(self, place: str) -> str:
        return ".".join(part for part in (self.key, place) if part)

    def refuse(self, place: str, reason: str) -> Refusal:
        """An empty ``place`` is this part itself."""
        return Refusal(reason, key=self.get_key(place), path=self.file.path)

    def check_stored_field(
        self, record: spec.Record | None, name: str, place: str, *, is_write: bool = False
    ) -> Iterator[Refusal]:
        """Refuse a counted field, and with ``is_write`` also the guest field. ``name`` can be
        a path through links and lists. A part that names no field passes."""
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
        try:
            croniter(cron).get_next(datetime)
        except CroniterBadDateError:
            yield self.refuse(
                "runs.onSchedule",
                f"'{cron}' never comes due. Write a date that exists, such as '0 9 28 2 *'.",
            )

    def check_access_name(self, slug: str, name: str) -> Iterator[Refusal]:
        """``name`` is what an entry of ``access`` writes after ``slug`` and a dot, or empty."""
        service_names = self.installation.access_names[slug]
        names_sentence = f"Its names are: {', '.join(sorted(service_names))}."
        if name and name not in service_names:
            yield self.refuse(
                "access",
                f"The service '{slug}' has no access named '{name}'. "
                + (names_sentence if service_names else f"It gives no names. Write only '{slug}'."),
            )
        elif service_names and not name:
            yield self.refuse(
                "access",
                f"'{slug}' alone names no access, so the token would permit each thing "
                f"that the sign-in grants. Write a dot and a name after it. {names_sentence}",
            )


class FileCheck(Check, ChosenByKey, ABC):
    """The check of one whole file, with a subclass for each ``kind``. Agent files do not come
    here: ``Agent.load_files`` reads them."""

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
    def check_contents(self) -> Iterator[Refusal]: ...

    def list_starters(self) -> dict[str, set[str]]:
        """The kinds of the workflows that start each workflow of the file, by its kind."""
        return {}


class WorkflowPartCheck(Check):
    def __init__(self, workflow_check: "BaseWorkflowCheck", place: str = "") -> None:
        super().__init__(workflow_check, place)
        self.workflow_check = workflow_check
        self.workflow = workflow_check.workflow
        self.runs = self.workflow.runs
        self.record = workflow_check.record
        self.fields = workflow_check.fields
