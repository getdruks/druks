"""What an agent reads and answers."""

from collections.abc import Iterator
from functools import cached_property
from typing import TYPE_CHECKING

from druks.manifests import spec
from druks.manifests.exceptions import Refusal

from .base import Check
from .entry import OutputCheck
from .template import Uses, ValueTemplateCheck

if TYPE_CHECKING:
    from .workflow import WorkflowCheck


class PromptCheck(Check):
    """What the check of an instruction and of a Step file with ``prompt`` share."""

    def check_documents(
        self, answered: spec.Instruction | spec.Step, givers: list[spec.Entry]
    ) -> Iterator[Refusal]:
        """One call of an instruction keeps one document, so ``answered`` has at most one
        ``markdown`` output. ``givers`` give the type of an output with only a name."""
        documents = [
            output.name
            for output in answered.outputs
            if (output.find_declaration(givers) or output).get_type(self.records).is_document
        ]
        if len(documents) > 1:
            names = " and ".join(f"'{name}'" for name in documents)
            yield self.refuse(
                "outputs",
                f"The instruction '{answered.name}' has {len(documents)} 'markdown' "
                f"outputs: {names}. One call keeps one document. Give the others the type "
                "'text'.",
            )


class InstructionCheck(PromptCheck):
    """The check of one instruction of an App file or a Workflow file against the steps that
    use it. Its prompt and each ``value`` of its outputs read what those steps have, and their
    workflows give the type of an output with only a name. ``checks`` holds the check of each
    workflow of the file."""

    def __init__(
        self,
        parent: Check,
        number: int,
        instruction: spec.Instruction,
        checks: list["WorkflowCheck"],
    ) -> None:
        super().__init__(parent, f"instructions.{number}")
        self.instruction = instruction
        self.users = [
            check for check in checks if check.workflow.uses_instruction(instruction.name)
        ]
        # A workflow on an unknown record takes its own refusal, and gives no type.
        self.placed_users = [check for check in self.users if check.has_known_record]
        self.output_checks = OutputCheck.list_checks(self, "outputs", instruction.outputs)

    @cached_property
    def uses(self) -> Uses:
        """The record and the values of each step that uses the instruction."""
        return [
            (step_check.record, step_check.values)
            for user in self.placed_users
            for step_check in user.step_checks
            if step_check.step.instruction == self.instruction.name
        ]

    def list_refusals(self) -> Iterator[Refusal]:
        if not self.users:
            yield from self.check_unused()
        elif self.placed_users:
            # The check of the outputs refuses givers that differ, so the first one counts.
            givers = [giver for user in self.placed_users for giver in user.givers]
            yield from self.check_documents(self.instruction, givers)
            if self.instruction.prompt:
                yield from ValueTemplateCheck(
                    self, "prompt", self.instruction.prompt, self.uses
                ).list_refusals()
            for check in self.output_checks:
                yield from self.check_output(check)

    def check_unused(self) -> Iterator[Refusal]:
        """Nothing gives a type to an output of an instruction that no step uses."""
        yield from self.check_documents(self.instruction, [])
        for check in self.output_checks:
            output = check.entry
            if not output.is_typed:
                yield check.refuse(
                    "",
                    f"The output '{output.name}' has only a name, and no step "
                    f"uses the instruction '{self.instruction.name}', so nothing gives "
                    "its type. Give the output a 'type'.",
                )
            elif output.writes:
                yield from check.check_writes(output)

    def check_output(self, check: OutputCheck) -> Iterator[Refusal]:
        output = check.entry
        declarations = [
            declaration
            for user in self.placed_users
            if (declaration := output.find_declaration(user.givers))
        ]
        # The check refuses givers that differ below, so the first one counts.
        declaration = declarations[0] if declarations else None
        if output.value:
            # A ``value`` also reads the outputs that the agent answers, because Druks
            # fills it after the answer.
            answered = {each.name for each in self.instruction.outputs if not each.value}
            uses = [(record, values | answered) for record, values in self.uses]
            yield from check.check_templates(declaration, uses)
        yield from check.check_value()
        if len(declarations) < len(self.placed_users):
            yield check.refuse(
                "",
                f"The output '{output.name}' has only a name, and no field of the "
                "record and no output of a step or an instruction has that name. "
                "Give the output a 'type'.",
            )
        # What the loader reads to make the type of a value.
        shapes = {
            each.model_dump_json(
                include={
                    "type",
                    "many",
                    "choices",
                    "max_length",
                    "max_items",
                    "minimum",
                    "maximum",
                    "fields",
                },
                exclude_defaults=True,
            )
            for each in declarations
        }
        if len(shapes) > 1:
            yield check.refuse(
                "",
                f"The output '{output.name}' has only a name, and the workflows "
                f"that use the instruction '{self.instruction.name}' do not give it "
                "one type. Give the output a 'type'.",
            )
        if output.writes and declaration:
            yield from check.check_writes(declaration)
