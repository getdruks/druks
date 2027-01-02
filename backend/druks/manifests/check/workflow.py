from abc import ABC, abstractmethod
from collections.abc import Iterator
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from druks.manifests import spec
from druks.manifests.exceptions import Refusal

from .base import Check, FileCheck
from .entry import EntryCheck, InputCheck, OutputCheck
from .instruction import InstructionCheck
from .runs import RunsCheck, StartsCheck
from .step import WorkflowStepCheck
from .template import ValueTemplateCheck

if TYPE_CHECKING:
    from .app import AppCheck
    from .installation import Installation


class BaseWorkflowCheck(Check, ABC):
    """``named`` holds the workflows that ``onWorkflowFinished`` can name besides the Workflow
    files."""

    workflow: spec.WorkflowPart
    record: spec.Record | None
    run_kind: str
    named: dict[str, spec.AppWorkflow]

    @property
    def has_known_record(self) -> bool:
        """True also for a workflow that names no record."""
        return bool(self.record or not self.workflow.record)

    @cached_property
    def fields(self) -> dict[str, spec.Field]:
        return self.record.fields_by_name if self.record else {}

    @cached_property
    def record_holds_a_sign_in(self) -> bool:
        return bool(self.record and self.record.holds_a_sign_in(self.records))

    @cached_property
    def sign_in_events(self) -> dict[str, spec.Watcher]:
        return self.installation.get_sign_in_events(self.workflow)

    @cached_property
    def sign_ins(self) -> dict[str, str]:
        """The service of each value that holds a sign-in, by the name of the value."""
        if self.record_holds_a_sign_in:
            key = self.record.key_field
            return {key.name: key.type}
        if not self.record and self.installation.is_on_sign_in(self.workflow):
            return {
                entry.name: entry.type
                for entry in self.workflow.inputs
                if entry.type in self.installation.sign_in_services
            }
        return {}

    @cached_property
    def givers(self) -> list[spec.Entry]:
        """What gives the type of a value with only a name."""
        return self.installation.manifests.list_typed_values(
            self.workflow, self.records, self.file.instructions
        )

    @cached_property
    def readable_names(self) -> list[set[str]]:
        """The names under ``workflow`` that each step can read, and last those after all the
        steps."""
        return self.installation.manifests.list_readable_names(
            self.workflow, self.file.instructions
        )

    @cached_property
    def repositories(self) -> list[str]:
        """What gives the workflow a repository, as the words of a refusal."""
        # A list gives no checkout, and an input named like a field is that field.
        return [
            f"the field '{name}'"
            for name, field in self.fields.items()
            if field.holds_one("repository")
        ] + [
            f"the input '{entry.name}'"
            for entry in self.workflow.inputs
            if entry.holds_one("repository") and entry.name not in self.fields
        ]

    @cached_property
    def step_checks(self) -> list[WorkflowStepCheck]:
        return [
            step.choose(WorkflowStepCheck.by_key)(self, number)
            for number, step in enumerate(self.workflow.steps)
        ]

    @cached_property
    def output_checks(self) -> list[OutputCheck]:
        return OutputCheck.list_checks(self, "outputs", self.workflow.outputs)

    @cached_property
    def runs_check(self) -> RunsCheck:
        return RunsCheck(self)

    def list_declarations(self, number: int) -> dict[str, spec.Entry | None]:
        """The part that types each value that the step ``number`` reads, by the name of the
        value. A field of the record wins over an input and an answer with its name."""
        declarations = {entry.name: entry for entry in self.workflow.inputs}
        for check in self.step_checks[:number]:
            for answer in check.typed_answers:
                declarations[answer.name] = answer.find_declaration(self.givers)
        return {name: self.fields.get(name, entry) for name, entry in declarations.items()}

    def check_workflow(self) -> Iterator[Refusal]:
        for check in InputCheck.list_checks(self, "inputs", self.workflow.inputs):
            yield from self.check_input(check)
        yield from StartsCheck(self).list_refusals()
        yield from self.runs_check.list_refusals()
        yield from self.check_repositories()
        yield from self.check_agent()
        yield from self.check_needs()
        for check in self.step_checks:
            yield from check.list_refusals()
        yield from self.check_note()
        yield from self.check_output_types()
        for check in self.output_checks:
            yield from self.check_output(check)
        yield from self.check_step_names()

    def check_input(self, check: InputCheck) -> Iterator[Refusal]:
        entry = check.entry
        # An input named like a field is that field.
        field = self.fields.get(entry.name)
        yield from check.check_stored_field(self.record, entry.name, "")
        yield from check.check_value()
        yield from check.check_sign_in()
        if field and field.type in ("approval", "guest"):
            kind = "a guest" if field.type == "guest" else "an approval"
            yield check.refuse(
                "", f"The input '{entry.name}' names {kind} field. Remove the input."
            )
        elif not (field or entry.is_typed):
            yield check.refuse(
                "",
                f"The input '{entry.name}' has only a name, and the workflow has no "
                "field of a record with that name. Give the input a 'type'.",
            )
        # An entry with only choices is a text.
        elif (
            field
            and entry.is_typed
            and (entry.held_type, entry.many) != (field.held_type, field.many)
        ):
            yield check.refuse(
                "",
                f"The input '{entry.name}' has the name of a field of the record, and "
                "its 'type' or its 'many' is not that of the field. The workflow writes "
                "the input to the field. Remove the 'type' of the input, or give the input "
                "another name.",
            )
        else:
            # The add writes the default of an input named like a field to the field.
            yield from check.check_default(field or entry)

    def check_repositories(self) -> Iterator[Refusal]:
        if len(self.repositories) > 1:
            yield self.refuse(
                "inputs",
                f"The workflow '{self.workflow.name}' has {' and '.join(self.repositories)}, "
                "each of the type 'repository'. A workflow works in one repository. Keep one, "
                "and give each other one the type 'text'.",
            )

    def check_agent(self) -> Iterator[Refusal]:
        read = self.workflow.agent_read
        if not read:
            return
        root, name = read
        declarations = self.list_declarations(0) if root == "workflow" else self.fields
        declaration = declarations.get(name)
        if not declaration or not declaration.holds_one("agent"):
            yield self.refuse(
                "agent",
                f"The {self.workflow.agent_source} does not give one agent. Read an input "
                "of the workflow or a field of its record that has the type 'agent' and "
                "no 'many'.",
            )

    def check_needs(self) -> Iterator[Refusal]:
        # No person wrote a note before the start, so a start reads none.
        values = self.readable_names[0] - {"note"}
        for name in self.workflow.needs:
            yield from self.check_stored_field(self.record, name, "needs")
            # A start reads a name with a dot through the fields of the record.
            is_record_path = self.record and self.record.has_path(name.split("."), self.records)
            if name not in values and not is_record_path:
                yield self.refuse(
                    "needs",
                    f"'{name}' names a value that no input and no field gives. Name an "
                    "input of the workflow or a field of its record.",
                )

    @abstractmethod
    def check_announcement(self, step_check: WorkflowStepCheck) -> Iterator[Refusal]: ...

    def check_note(self) -> Iterator[Refusal]:
        if not self.workflow.can_request_changes:
            return
        entry_words, field_words = "An input or an output", "A field of the record"
        places = [
            (entry_words, "inputs", self.workflow.inputs),
            (entry_words, "outputs", self.workflow.outputs),
            # A value of the workflow hides the field of the record with its name.
            (field_words, "record", self.fields.values()),
            *(
                (entry_words, f"steps.{number}", check.answers)
                for number, check in enumerate(self.step_checks)
            ),
        ]
        for words, place, entries in places:
            if "note" in {entry.name for entry in entries}:
                yield self.refuse(
                    place,
                    f"{words} cannot take the name 'note' in a workflow with "
                    "'requestChanges'. Druks gives each step the value workflow.note "
                    "there. Give it another name.",
                )

    def check_output_types(self) -> Iterator[Refusal]:
        step_outputs = [each for check in self.step_checks for each in check.output_checks]
        for check in [*self.output_checks, *step_outputs]:
            yield from check.check_value()
            if not check.entry.find_declaration(self.givers):
                yield check.refuse(
                    "",
                    f"The output '{check.entry.name}' has only a name, and no field of the "
                    "record and no output of a step or an instruction has that name. "
                    "Give the output a 'type'.",
                )

    def check_output(self, check: OutputCheck) -> Iterator[Refusal]:
        output = check.entry
        declaration = output.find_declaration(self.givers)
        if declaration and declaration.type == "guest":
            yield check.refuse(
                "", f"The output '{output.name}' names a guest field. Remove the output."
            )
        yield from check.check_stored_field(self.record, output.name, "")
        yield from check.check_sign_in(self.sign_ins)
        yield from self.check_output_name(check)
        if output.value:
            yield check.refuse(
                "value",
                f"The output '{output.name}' of the workflow has a 'value'. Only an "
                "output of a step takes one. Move the 'value' to an output of a step "
                "with this name.",
            )

    def check_output_name(self, check: OutputCheck) -> Iterator[Refusal]:
        name = check.entry.name
        # A finished run gives its inputs and outputs to its listeners under one set of names.
        if name in {entry.name for entry in self.workflow.inputs}:
            yield check.refuse(
                "name",
                f"The workflow has an input and an output with the name '{name}'. "
                "Give the output another name.",
            )

    def check_step_names(self) -> Iterator[Refusal]:
        values = self.readable_names[-1] | self.fields.keys()
        values |= {output.name for output in self.workflow.outputs}
        for check in self.step_checks:
            if check.step.name in values:
                yield check.refuse(
                    "name",
                    f"The step '{check.step.name}' has the name of a value of its workflow. "
                    "'needs' names values, never steps. Give the step another name.",
                )

    def check_empty_items(
        self, check: Check, place: str, name: str, steps: list[spec.WorkflowStep], reader: str
    ) -> Iterator[Refusal]:
        """Refuse the list ``name`` when one of ``steps``, those that can end before it is
        read, can give it with an empty item. ``reader`` is what the refusal calls the part
        that takes no empty item."""
        for step in steps:
            if self.installation.manifests.can_give_empty_items(step, name):
                yield check.refuse(
                    place,
                    f"'{name}' can hold an empty item, because '{step.name}' has 'forEach' and "
                    f"'{step.uses}' does not always give it. {reader} takes no empty item. "
                    f"Remove 'optional' from the output '{name}' of the Workflow file "
                    f"'{step.uses}'.",
                )


class AppWorkflowCheck(BaseWorkflowCheck):
    def __init__(self, parent: "AppCheck", number: int, workflow: spec.AppWorkflow) -> None:
        super().__init__(parent, f"workflows.{number}")
        self.workflow = workflow
        self.record = self.records.get(workflow.record)
        self.run_kind = f"{parent.manifest.name}.{workflow.name}"
        self.named = parent.workflows_by_name

    def list_refusals(self) -> Iterator[Refusal]:
        if not self.has_known_record:
            yield self.refuse(
                "record",
                f"'{self.workflow.record}' names no record of the app. Name one of its "
                "records, or add the record.",
            )
            return
        yield from self.check_workflow()
        yield from self.runs_check.check_finished()
        yield from self.runs_check.check_events_of_people()

    def check_announcement(self, step_check: WorkflowStepCheck) -> Iterator[Refusal]:
        if not self.record:
            yield step_check.refuse(
                "announce",
                f"The workflow '{self.workflow.name}' has no record, so no row shows the "
                "sentence. Use 'announce' in a workflow with a record.",
            )
            return
        uses = [(self.record, step_check.later_values)]
        check = ValueTemplateCheck(step_check, "announce", step_check.step.announce, uses)
        yield from check.list_refusals()
        # Druks fills the sentence after the step, with no workspace.
        if "workspace" in check.undeclared:
            yield check.refuse(
                "", "'announce' cannot read 'workspace'. Use record, workflow or now."
            )


class WorkflowFileCheck(FileCheck, BaseWorkflowCheck, key="Workflow"):
    def __init__(self, installation: "Installation", path: Path, manifest: spec.Workflow) -> None:
        super().__init__(installation, path, manifest)
        self.workflow = manifest
        self.record = None
        self.run_kind = manifest.name
        self.named = {}

    def check_contents(self) -> Iterator[Refusal]:
        instruction_checks = [
            InstructionCheck(self, number, instruction, [self])
            for number, instruction in enumerate(self.manifest.instructions)
        ]
        yield from self.check_workflow()
        yield from self.check_no_file()
        yield from self.runs_check.check_finished()
        yield from self.runs_check.check_events_of_people()
        for check in instruction_checks:
            yield from check.list_refusals()

    def check_no_file(self) -> Iterator[Refusal]:
        workflow = self.manifest
        places = [
            ("inputs", workflow.inputs),
            ("outputs", workflow.outputs),
            *(
                (f"steps.{number}.outputs", step.outputs)
                for number, step in enumerate(workflow.steps)
            ),
            *(
                (f"instructions.{number}.outputs", instruction.outputs)
                for number, instruction in enumerate(workflow.instructions)
            ),
        ]
        for place, entries in places:
            for check in EntryCheck.list_checks(self, place, entries):
                yield from check.check_no_file("a Workflow file")

    def check_announcement(self, step_check: WorkflowStepCheck) -> Iterator[Refusal]:
        yield step_check.refuse("announce", "Only an App file takes 'announce'. Remove 'announce'.")

    def check_output_name(self, check: OutputCheck) -> Iterator[Refusal]:
        name = check.entry.name
        # A caller fills the input of 'forEach' from its template, not from a value of that
        # name, so the list that comes back replaces no value that the call read.
        if name not in self.installation.item_inputs[self.manifest.name]:
            yield from super().check_output_name(check)
        yield from self.check_empty_items(
            check, "", name, self.workflow.steps, "An output of a Workflow file"
        )
