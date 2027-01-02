"""The App files."""

import importlib.util
import pkgutil
from collections.abc import Iterator
from functools import cached_property
from itertools import pairwise
from pathlib import Path

from druks.apps.base import RESERVED_NAMES
from druks.manifests import spec
from druks.manifests.exceptions import Refusal
from druks.models import snake_name

from .base import FileCheck, find_circle
from .field import CountedFieldCheck, MetricsCheck
from .instruction import InstructionCheck
from .record import RecordCheck, SavesCheck
from .view import TableCheck
from .workflow import AppWorkflowCheck


class AppCheck(FileCheck):
    @cached_property
    def workflows_by_name(self) -> dict[str, spec.AppWorkflow]:
        return {workflow.name: workflow for workflow in self.manifest.workflows}

    @cached_property
    def record_numbers(self) -> dict[str, int]:
        """The place of the first record of each name, by the type of its runs."""
        numbers = {}
        for number, record in enumerate(self.manifest.records):
            numbers.setdefault(snake_name(record.name), number)
        return numbers

    @cached_property
    def owners(self) -> dict[str, dict[str, str]]:
        """Each listed record, with the field of each other record that lists it, by the names
        of the two."""
        owners = {}
        for record in self.manifest.records:
            for field in record.fields:
                if field.lists_rows(self.records) and field.type != record.name:
                    owners.setdefault(field.type, {})[record.name] = field.name
        return owners

    @cached_property
    def answers(self) -> set[tuple[str | None, str]]:
        """The record of a workflow and the name of an answer, for each answer of a step."""
        return {
            (check.workflow.record, answer.name)
            for check in self.workflow_checks
            for step_check in check.step_checks
            for answer in step_check.answers
        }

    @cached_property
    def record_checks(self) -> list[RecordCheck]:
        return [
            RecordCheck(self, number, record) for number, record in enumerate(self.manifest.records)
        ]

    @cached_property
    def workflow_checks(self) -> list[AppWorkflowCheck]:
        return [
            AppWorkflowCheck(self, number, workflow)
            for number, workflow in enumerate(self.manifest.workflows)
        ]

    def check_contents(self) -> Iterator[Refusal]:
        app = self.manifest
        yield from self.check_app_name()
        if app.python:
            yield from self.check_package()
        yield from self.check_counted_fields()
        yield from self.check_app_fields()
        yield from MetricsCheck(self, app, "app").list_refusals()
        yield from self.check_views()
        yield from self.check_navigation()
        for check in self.record_checks:
            yield from check.list_refusals()
        yield from self.check_owners()
        for check in self.record_checks:
            if check.record.saves:
                yield from SavesCheck(check).list_refusals()
            yield from check.check_guest_field()
        for check in self.workflow_checks:
            yield from check.list_refusals()
        yield from self.check_add_forms()
        for number, instruction in enumerate(app.instructions):
            yield from InstructionCheck(
                self, number, instruction, self.workflow_checks
            ).list_refusals()
        for check in self.record_checks:
            yield from check.check_keyless_lists()

    def check_app_name(self) -> Iterator[Refusal]:
        app = self.manifest
        if app.name in RESERVED_NAMES:
            yield self.refuse(
                "name",
                f"An app cannot take the name '{app.name}'. The dashboard has its own page "
                f"at /{app.name}. Give the app another name.",
            )
        if app.name in self.installation.python_apps:
            yield self.refuse(
                "name",
                f"An installed Python app has the name '{app.name}'. An App file cannot "
                "take it. Give the app of the file another name.",
            )
        actions = [
            *(
                f"{action}_{snake_name(record.name)}"
                for record in app.records
                for action in ("add", "edit", "remove", "list")
            ),
            *(f"start_{workflow.name}" for workflow in app.workflows),
        ]
        doubled = next((name for name in actions if name.startswith(f"{app.name}_")), None)
        if doubled:
            yield self.refuse(
                "name",
                f"The action '{doubled}' of the app starts with the name of the app, "
                f"'{app.name}'. Druks puts the name of the app before each action, so it "
                "cannot tell the two apart. Give the app another name.",
            )

    def check_package(self) -> Iterator[Refusal]:
        """Check the package that ``python`` names. An App file makes the tables and the
        services of its app, so the package holds none."""
        package = self.manifest.python
        holder = self.installation.package_holders[package]
        if holder != self.path:
            yield self.refuse(
                "python",
                f"The package '{package}' is the package of {holder}. "
                "A package belongs to one app. Name another package, or remove 'python'.",
            )
        # Python finds a top-level package and lists its modules without importing
        # it, so the check runs no code of the app.
        found = importlib.util.find_spec(package)
        if not (found and found.submodule_search_locations):
            yield self.refuse(
                "python",
                f"'{package}' names no installed package. Install the package, or remove 'python'.",
            )
            return
        folders = found.submodule_search_locations
        modules = {module.name for module in pkgutil.iter_modules(folders)}
        if "services" in modules:
            yield self.refuse(
                "python",
                f"The package '{package}' has a 'services' module. Each service "
                "is its own package or a Service file. Move the service out of the "
                "package.",
            )
        if "models" in modules:
            yield self.refuse(
                "python",
                f"The package '{package}' has a 'models' module. The App file "
                "makes the tables of the app. Make each table a record of the file.",
            )
        if "manifest" in modules:
            yield self.refuse(
                "python",
                f"The package '{package}' has a 'manifest' module. Druks makes "
                f"'{package}.manifest' with the classes of the file. Give the "
                "module another name.",
            )
        if any((Path(folder) / "migrations").is_dir() for folder in folders):
            yield self.refuse(
                "python",
                f"The package '{package}' has a 'migrations' folder. The App "
                "file makes the tables of the app. Remove the folder.",
            )

    def check_counted_fields(self) -> Iterator[Refusal]:
        """Check each counted field of a record. Counted fields that count each other in a
        circle give no number."""
        reads = {}
        places = {}
        for record_check in self.record_checks:
            for index, field in enumerate(record_check.record.fields):
                if field.is_counted:
                    record = record_check.record
                    check = CountedFieldCheck(record_check, f"fields.{index}", field, record)
                    name = f"{record.name}.{field.name}"
                    places[name] = check.get_key(field.count_key)
                    reads[name] = yield from check.list_refusals()
        if circle := find_circle(reads):
            yield self.refuse(
                places[circle[0]],
                f"These fields count each other: {' -> '.join(circle)}. "
                "Make one of them count a field that a table holds.",
            )

    def check_app_fields(self) -> Iterator[Refusal]:
        for index, field in enumerate(self.manifest.fields):
            place = f"fields.{index}"
            if field.is_status:
                yield self.refuse(
                    f"{place}.status", "The app has no row. Remove 'status' from this field."
                )
            if field.is_image:
                yield self.refuse(
                    f"{place}.image",
                    "An app has no picture field. Put 'image' on a file of a record.",
                )
            if field.is_hidden:
                yield self.refuse(
                    f"{place}.hidden",
                    "Druks shows a field of the app only where the file names it. Remove 'hidden'.",
                )
            if field.is_counted:
                yield from CountedFieldCheck(self, place, field, holder=None).list_refusals()
            else:
                yield self.refuse(
                    place,
                    "The app has no row. Give a number with 'count', 'sum', 'max' or 'median'.",
                )

    def check_views(self) -> Iterator[Refusal]:
        """Refuse a view of the app whose ``name`` a record or the address of a list has, and
        one whose ``rows`` names no record."""
        for check in self.record_checks:
            yield from check.check_views()
        table_checks = [
            table_check for check in self.record_checks for table_check in check.list_table_checks()
        ]
        for index, view in enumerate(self.manifest.views):
            if view.name in self.records or view.name in self.record_numbers:
                yield self.refuse(
                    f"views.{index}.name",
                    f"'{view.name}' names a record or the address of its pages. Give the "
                    "view another name.",
                )
            if view.table.rows in self.records:
                record = self.records[view.table.rows]
                table_checks.append(TableCheck(self, f"views.{index}.table", record, view.table))
            else:
                yield self.refuse(
                    f"views.{index}.table.rows",
                    f"'{view.table.rows}' names no record of the app. Name one of its records.",
                )
        for check in table_checks:
            yield from check.list_refusals()

    def check_navigation(self) -> Iterator[Refusal]:
        names = self.manifest.navigation
        navigable_names = self.manifest.navigable_names
        for index, name in enumerate(names):
            if name not in navigable_names:
                yield self.refuse(
                    f"navigation.{index}",
                    f"'{name}' names no view and no record with a page. Name a view of the "
                    "app, or a record with a workflow or an editable field.",
                )
            elif name in names[:index]:
                yield self.refuse(
                    f"navigation.{index}", f"'{name}' occurs twice in navigation. Name it once."
                )

    def check_owners(self) -> Iterator[Refusal]:
        """Records that list each other have no first row."""
        if circle := find_circle(self.owners):
            # Each record of the circle lists the next one, and the last is the first.
            chain = ", ".join(f"'{first}' lists '{second}'" for first, second in pairwise(circle))
            yield self.refuse(
                f"records.{list(self.records).index(circle[0])}",
                f"These records list each other with no end: {chain}. Remove one of "
                "these 'many' fields.",
            )

    def check_add_forms(self) -> Iterator[Refusal]:
        """The add form of a record holds the inputs of each workflow that runs
        ``onRecordAdd`` on it, so an input has one type in all of them."""
        types = {}
        for check in self.workflow_checks:
            if check.workflow.runs.on_record_add and check.record:
                for index, entry in enumerate(check.workflow.inputs):
                    # An input named like a field takes the type of the field.
                    declared = check.fields.get(entry.name, entry).type
                    if declared:
                        first = types.setdefault((check.record.name, entry.name), declared)
                        if first != declared:
                            yield check.refuse(
                                f"inputs.{index}",
                                f"The add form of '{check.record.name}' has the input "
                                f"'{entry.name}' twice, with the types '{first}' and "
                                f"'{declared}'. Give the input one type in each workflow "
                                "that runs 'onRecordAdd'.",
                            )

    def list_starters(self) -> dict[str, set[str]]:
        fields_by_record = {record.name: record.fields for record in self.manifest.records}
        starters = {}
        for kind, workflow in self.manifest.list_workflows().items():
            watched = {change.partition(".")[0] for change in workflow.runs.on_record_change}
            starters[kind] = {
                # A name of a workflow of the file means that workflow, and else a Workflow
                # file.
                *(
                    f"{self.manifest.name}.{name}" if name in self.workflows_by_name else name
                    for name in workflow.runs.on_workflow_finished
                ),
                # A workflow starts the workflows that listen to its record, and never
                # itself that way. Its steps can also change the rows that its record
                # lists.
                *(
                    f"{self.manifest.name}.{other.name}"
                    for other in self.manifest.workflows
                    if other.name != workflow.name
                    and (
                        other.record in watched
                        or any(
                            field.lists_rows(watched)
                            for field in fields_by_record.get(other.record, ())
                        )
                    )
                ),
            }
        return starters
