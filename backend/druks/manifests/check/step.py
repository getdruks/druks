from collections.abc import Iterator
from functools import cached_property
from typing import TYPE_CHECKING

from pydantic import JsonValue

from druks.files import File
from druks.manifests import spec
from druks.manifests.exceptions import Refusal
from druks.registry import ChosenByKey
from druks.services.github import Github

from .base import WorkflowPartCheck
from .box import BoxCheck
from .entry import OutputCheck
from .service import StepClientCheck
from .template import ValueTemplateCheck, list_templates

if TYPE_CHECKING:
    from .workflow import BaseWorkflowCheck


class WorkflowStepCheck(WorkflowPartCheck, ChosenByKey):
    """``values`` names what the step can read under ``workflow``, and ``later_values`` what
    it can read there after its work."""

    def __init__(self, workflow_check: "BaseWorkflowCheck", number: int) -> None:
        super().__init__(workflow_check, f"steps.{number}")
        self.number = number
        self.step = self.workflow.steps[number]
        self.values, self.later_values = workflow_check.readable_names[number : number + 2]
        self.uses = [(self.record, self.values)]
        self.output_checks = OutputCheck.list_checks(self, "outputs", self.step.outputs)

    @property
    def earlier_steps(self) -> list[spec.WorkflowStep]:
        """The steps that can end before this one starts."""
        # A later 'ask' step can send the run back above this one. This step then runs again
        # after steps below it ended.
        if self.workflow.can_request_changes:
            return self.workflow.steps
        return self.workflow.steps[: self.number]

    @cached_property
    def answers(self) -> list[spec.Output]:
        return self.installation.manifests.list_step_outputs(self.step, self.file.instructions)

    @property
    def typed_answers(self) -> list[spec.Entry]:
        return self.answers

    def list_refusals(self) -> Iterator[Refusal]:
        step = self.step
        for name in step.needs:
            yield from self.check_read(name, "needs")
        if step.when:
            yield from self.check_template(step.when, "when")
        if step.repeat:
            yield from self.check_template(step.repeat.until, "repeat.until", after=True)
        # Only an ``ask`` step has a message. Its refusal comes before that of ``announce``.
        if step.message:
            yield from self.check_template(step.message, "message")
        if step.announce:
            yield from self.workflow_check.check_announcement(self)
        yield from self.check_work()
        for answer in self.typed_answers:
            yield from self.check_answer(answer)
        for check in self.output_checks:
            yield from self.check_output(check)
        yield from self.check_agent()

    def check_work(self) -> Iterator[Refusal]:
        yield from ()

    def check_template(self, text: str, place: str, *, after: bool = False) -> Iterator[Refusal]:
        """``after`` says that the step fills the template when it has its answers."""
        uses = [(self.record, self.later_values)] if after else self.uses
        yield from ValueTemplateCheck(self, place, text, uses).list_refusals()

    def has_value(self, name: str) -> bool:
        path = name.split(".")
        return path[0] in self.values or bool(
            self.record and self.record.has_path(path, self.records)
        )

    def check_read(self, name: str, place: str) -> Iterator[Refusal]:
        yield from self.check_stored_field(self.record, name, place)
        if not self.has_value(name):
            yield self.refuse(
                place,
                f"'{name}' names a value that no input, field or earlier output gives. Name an "
                "input, a field of the record, or an output of an earlier step.",
            )
        # A step reads its record one link deep, so a longer name is always empty.
        elif name.count(".") > 1:
            yield self.refuse(
                place,
                f"'{name}' reads through more than one link. A step reads a field of its "
                "record or a field of a linked row, such as product.profile. Name a value "
                "that one link reaches.",
            )

    def check_answer(self, answer: spec.Entry) -> Iterator[Refusal]:
        # An answer named like a field of the record writes that field.
        yield from self.check_stored_field(self.record, answer.name, "", is_write=True)
        yield from OutputCheck(self, "", answer).check_sign_in(self.workflow_check.sign_ins)
        field = self.fields.get(answer.name)
        is_emptied_by_script = self.step.run and not answer.is_typed
        if field and field.type == "approval" and not is_emptied_by_script:
            yield self.refuse(
                "",
                f"The output '{answer.name}' names an approval field. "
                "Only a script can empty it. Give the output only a name and print null.",
            )
            return
        declaration = field or answer.find_declaration(self.workflow_check.givers)
        yield from self.check_file_answer(
            answer, is_file=bool(declaration and declaration.type == "file")
        )
        if field:
            yield from self.check_field_answer(answer, field)

    def check_file_answer(self, answer: spec.Entry, *, is_file: bool) -> Iterator[Refusal]:
        if is_file and answer.value:
            yield self.refuse(
                "",
                f"The output '{answer.name}' is a file and has a 'value'. Remove the 'value'.",
            )

    def check_field_answer(self, answer: spec.Entry, field: spec.Field) -> Iterator[Refusal]:
        is_shaped = answer.type or answer.choices or answer.fields
        if is_shaped and (answer.held_type, answer.many) != (field.held_type, field.many):
            yield self.refuse_shape(answer, "Remove the 'type' of the output")

    def refuse_shape(self, answer: spec.Entry, fix: str) -> Refusal:
        return self.refuse(
            "",
            f"The output '{answer.name}' has the name of a field of the record, "
            "and its 'type' or its 'many' is not that of the field. The workflow "
            f"writes the output to the field. {fix}, or give the output another "
            "name.",
        )

    def check_output(self, check: OutputCheck) -> Iterator[Refusal]:
        if check.entry.value:
            declaration = check.entry.find_declaration(self.workflow_check.givers)
            yield from check.check_templates(declaration, self.uses)

    def check_agent(self) -> Iterator[Refusal]:
        # 'services: []' is a value too: the step keeps no service of the agent.
        if "services" not in self.step.model_fields_set:
            return
        if not self.installation.manifests.has_agent(self.step):
            yield self.refuse(
                "services",
                "The step has 'services', and no agent answers it. Only an "
                "'instruction' step, or a 'uses' step on a Step file with a 'prompt', "
                "takes 'services'. Remove 'services'.",
            )
        elif not self.workflow.agent:
            yield self.refuse(
                "services",
                "The step has 'services', and the workflow has no 'agent'. A step "
                "keeps services only of the agent of its workflow. Add 'agent' to the "
                "workflow, or remove 'services'.",
            )

    def check_skills(
        self, answered: spec.Instruction | spec.Step, answered_words: str, place: str
    ) -> Iterator[Refusal]:
        if not (self.workflow.agent and answered.skills):
            return
        source = self.workflow.agent_source
        agent = f"from {source}" if source else f"'{self.workflow.agent}'"
        yield self.refuse(
            place,
            f"The workflow has the agent {agent}, and {answered_words} has "
            "'skills'. The agent brings the skills: each step of the workflow gets "
            f"the skills of the agent, and no other. Remove 'skills' from {answered_words}, "
            "or remove 'agent' from the workflow.",
        )


class ValueStepCheck(WorkflowStepCheck, key="value"): ...


class FailStepCheck(WorkflowStepCheck, key="fail"):
    def check_work(self) -> Iterator[Refusal]:
        yield from self.check_template(self.step.fail, "fail")


class RemoveStepCheck(WorkflowStepCheck, key="remove"):
    def check_work(self) -> Iterator[Refusal]:
        step, records = self.step, self.records
        field = self.fields.get(step.remove)

        if not self.record:
            yield self.refuse(
                "remove",
                f"The workflow '{self.workflow.name}' has no record. Use 'remove' "
                "in a workflow with a record.",
            )
        elif not field or not field.lists_rows(records):
            yield self.refuse(
                "remove",
                f"'{step.remove}' names no 'many' field of '{self.record.name}' "
                "that lists a record. Name a field that lists a record.",
            )
        elif not records[field.type].key_field:
            yield self.refuse(
                "remove",
                f"The record '{field.type}' has no key. Give '{field.type}' "
                "a field with 'key: true'.",
            )
        else:
            check = ValueTemplateCheck(self, "where", step.where, self.uses, records[field.type])
            yield from check.list_refusals()


class AskStepCheck(WorkflowStepCheck, key="ask"):
    def list_refusals(self) -> Iterator[Refusal]:
        yield from self.check_request_changes()
        yield from super().list_refusals()

    def check_request_changes(self) -> Iterator[Refusal]:
        target = self.step.request_changes
        names_above = [step.name for step in self.workflow.steps[: self.number]]
        if target in names_above:
            # The run does each step from the named one down to the question again.
            for position in range(names_above.index(target), self.number):
                if self.workflow.steps[position].once:
                    yield self.workflow_check.refuse(
                        f"steps.{position}.once",
                        f"The step '{names_above[position]}' has 'once: true', and "
                        f"'requestChanges' of the step '{self.step.name}' runs it again. "
                        "Remove 'once: true', or name a step below it in "
                        "'requestChanges'.",
                    )
        elif target:
            yield self.refuse(
                "requestChanges",
                f"'{target}' names no step above '{self.step.name}'. Name "
                "a step of this workflow that comes before the 'ask' step.",
            )

    def check_work(self) -> Iterator[Refusal]:
        step = self.step
        approval_field = self.fields.get(step.approves)
        covered_names = approval_field.covers if approval_field else []
        if approval_field and approval_field.type == "approval":
            for name in covered_names:
                if name not in step.ask:
                    yield self.refuse(
                        "ask",
                        f"The approval '{approval_field.name}' covers '{name}'. "
                        f"Add '{name}' to 'ask'.",
                    )
        elif step.approves:
            yield self.refuse(
                "approves",
                f"'{step.approves}' is no approval field of the record. "
                "Name an approval field or remove 'approves'.",
            )
        for name in step.ask:
            read_refusals = list(self.check_read(name, "ask"))
            yield from read_refusals
            if not read_refusals and name not in covered_names:
                yield from self.check_question(name)

    def check_question(self, name: str) -> Iterator[Refusal]:
        declaration = self.workflow.find_asked(name, self.records, self.workflow_check.givers)
        form = declaration and declaration.get_asked_form(self.records)
        if not form:
            yield self.refuse(
                "ask",
                f"'{name}' holds a value that an 'ask' step cannot show. An 'ask' "
                "step shows a text, a markdown, a file, rows, and each item of a "
                "'many' text as a question. Name a value of one of these types.",
            )
        elif form == "rows":
            # Only the table needs this check: the questions of a step leave out an empty item.
            yield from self.workflow_check.check_empty_items(
                self, "ask", name, self.earlier_steps, "The table of an 'ask' step"
            )


class ActorStepCheck(WorkflowStepCheck):
    @property
    def sign_ins(self) -> dict[str, str]:
        """The service of each sign-in that the step can act with, by the name of the sign-in.
        With ``actor``, the step has one to each service that people sign in to, named by the
        slug."""
        if self.step.actor:
            return {slug: slug for slug in self.installation.sign_in_services}
        return self.workflow_check.sign_ins

    def check_actor(self) -> Iterator[Refusal]:
        actor = self.step.actor
        if not actor:
            return
        # An input named like a field is that field.
        entries = [*self.fields.values(), *self.workflow.inputs]
        declaration = next((entry for entry in entries if entry.name == actor), None)
        if not declaration:
            yield self.refuse(
                "actor",
                f"'{actor}' names no field of the record and no input of the workflow. "
                "Name a field or an input of the type 'user'.",
            )
        elif declaration.type != "user":
            yield self.refuse(
                "actor",
                f"'{actor}' has the type '{declaration.held_type}', and a step acts "
                f"only as a user of Druks. Give '{actor}' the type 'user', or name a "
                "field or an input that has it.",
            )
        if self.workflow_check.record_holds_a_sign_in:
            yield self.refuse(
                "actor",
                f"The step has 'actor', and the key of '{self.record.name}' is a sign-in. A run "
                "on such a row acts as the person who signed in already. Remove 'actor', "
                "or use another record.",
            )


class CallStepCheck(ActorStepCheck, key="call"):
    @cached_property
    def client_check(self) -> StepClientCheck:
        return StepClientCheck(self, self.step, self.sign_ins)

    def check_work(self) -> Iterator[Refusal]:
        yield from self.check_actor()
        yield from self.client_check.list_refusals()
        signature = self.client_check.signature
        for name, value in self.step.arguments.items():
            parameter = signature and signature.parameters.get(name)
            if parameter and parameter.annotation in (File, File | None):
                yield from self.check_file_argument(name, value)
            else:
                for place, text in list_templates(value, f"with.{name}"):
                    yield from self.check_template(text, place)

    def check_file_argument(self, name: str, value: JsonValue) -> Iterator[Refusal]:
        declaration = None

        # ast-grep-ignore: rule-3 -- A file gives an argument of any JSON type.
        if isinstance(value, str):
            check = ValueTemplateCheck(self, f"with.{name}", value, self.uses)
            yield from check.list_refusals()

            if not check.template:
                return
            root, path = spec.split_read(check.template)

            # A step reads its record one link deep.
            if root == "record" and self.record and len(path) <= 2:
                declaration = self.record.find_field(path, self.records)
            elif root == "workflow" and len(path) == 1:
                declaration = self.workflow_check.list_declarations(self.number).get(path[0])
        if not declaration or declaration.type != "file":
            yield self.refuse(
                f"with.{name}",
                f"{self.step.call} takes a file for '{name}'. Give one expression that "
                "reads a file field, a file input or an earlier file output.",
            )

    def check_file_answer(self, answer: spec.Entry, *, is_file: bool) -> Iterator[Refusal]:
        yield from super().check_file_answer(answer, is_file=is_file)
        signature = self.client_check.signature
        if not signature or answer.value:
            return
        if signature.return_annotation in (File, File | None):
            if answer.source or not is_file:
                yield self.refuse(
                    "", f"{self.step.call} gives one file. Use a file output without 'from'."
                )
        elif is_file:
            yield self.refuse(
                "",
                f"The output '{answer.name}' is a file, but {self.step.call} gives no "
                "file. Remove the output or call a method that gives a file.",
            )


class RunStepCheck(ActorStepCheck, BoxCheck, key="run"):
    @property
    def has_repository(self) -> bool:
        return bool(self.workflow_check.repositories)

    def check_work(self) -> Iterator[Refusal]:
        yield from self.check_secrets()
        yield from self.check_actor()
        yield from self.check_access()
        yield from self.check_script()


class InstructionStepCheck(RunStepCheck, key="instruction"):
    def check_output(self, check: OutputCheck) -> Iterator[Refusal]:
        if not check.entry.value:
            yield check.refuse(
                "",
                f"The step calls an instruction, and nothing gives its output "
                f"'{check.entry.name}'. The agent answers only the outputs of the "
                "instruction. Move the output to the instruction, or give it a "
                "'value'.",
            )
        yield from super().check_output(check)

    def check_agent(self) -> Iterator[Refusal]:
        name = self.step.instruction
        instruction = self.file.instructions.get(name)
        if not instruction:
            yield self.refuse(
                "instruction",
                f"'{name}' names no instruction of the file. Name one of "
                "its instructions, or add the instruction.",
            )
        else:
            yield from self.check_skills(instruction, f"the instruction '{name}'", "instruction")
        yield from super().check_agent()


class UsesStepCheck(WorkflowStepCheck, key="uses"):
    """``used_file`` is the Step file or the Workflow file that ``uses`` names, and None when
    no file has the name."""

    def __init__(self, workflow_check: "BaseWorkflowCheck", number: int) -> None:
        super().__init__(workflow_check, number)
        self.step_file = self.installation.steps.get(self.step.uses)
        self.used_file = self.installation.manifests.find_used(self.step)

    def list_refusals(self) -> Iterator[Refusal]:
        yield from super().list_refusals()
        yield from self.check_for_each()
        if self.step_file:
            yield from self.check_box_of_step_file()
        if self.used_file:
            yield from self.check_inputs_of_file()
        else:
            yield self.refuse(
                "uses",
                f"'{self.step.uses}' names no Step file and no Workflow file. Add the file, or "
                "correct the name.",
            )

    def check_agent(self) -> Iterator[Refusal]:
        if self.step_file:
            yield from self.check_skills(
                self.step_file, f"the Step file '{self.step.uses}'", "uses"
            )
        yield from super().check_agent()

    def check_for_each(self) -> Iterator[Refusal]:
        yield from ()

    def check_box_of_step_file(self) -> Iterator[Refusal]:
        step_file = self.step_file
        asked_services = step_file.list_access_services()
        has_github_input = any(entry.type == Github.slug for entry in step_file.inputs)
        if (
            Github.slug in asked_services
            and not self.workflow_check.repositories
            and not has_github_input
        ):
            yield self.refuse(
                "uses",
                f"The Step file '{self.step.uses}' needs the GitHub token of a repository. "
                "Give the workflow a field or input of type 'repository'.",
            )
        sign_ins = self.workflow_check.sign_ins
        for entry in step_file.inputs:
            if entry.type in asked_services and sign_ins.get(entry.name) != entry.type:
                yield self.refuse(
                    "uses",
                    f"The Step file '{self.step.uses}' gives its box the sign-in "
                    f"'{entry.name}', and the key of the record is no '{entry.type}' "
                    f"named '{entry.name}'. A Step file gets only the sign-in that the "
                    "key of the row holds. Use it in a workflow whose record has "
                    "that key.",
                )

    def check_inputs_of_file(self) -> Iterator[Refusal]:
        used_file, uses = self.used_file, self.step.uses
        inputs_outside_for_each = [
            entry for entry in used_file.inputs if entry.name not in self.step.for_each
        ]
        for entry in inputs_outside_for_each:
            yield from self.check_stored_field(self.record, entry.name, "uses")
            if entry.is_required and not entry.has_default and not self.has_value(entry.name):
                yield self.refuse(
                    "uses",
                    f"The {used_file.kind} file '{uses}' needs the input "
                    f"'{entry.name}', and no input, field or earlier output has that "
                    "name. Give the workflow an input, a field of its record or an "
                    f"output of an earlier step with the name '{entry.name}'.",
                )
        if used_file.kind == "Workflow" and self.installation.is_on_sign_in(used_file):
            yield self.refuse(
                "uses",
                f"Each run of the Workflow file '{uses}' is on the sign-in of a "
                "person, and only the event of a watcher gives one. Name another "
                "Workflow file.",
            )
        for entry in inputs_outside_for_each:
            if entry.many:
                reader = f"The input '{entry.name}' of the {used_file.kind} file '{uses}'"
                yield from self.workflow_check.check_empty_items(
                    self, "uses", entry.name, self.earlier_steps, reader
                )


class ForEachStepCheck(UsesStepCheck, key="for_each"):
    @cached_property
    def typed_answers(self) -> list[spec.Entry]:
        """The outputs of the called Workflow file, each with the type that the file gives it.
        The step gives a list of each one."""
        # A Step file can have the same name, and then ``used_file`` is the Step file.
        if self.step.uses in self.installation.workflows:
            return self.installation.manifests.list_typed_outputs(
                self.installation.workflows[self.step.uses]
            )
        return self.answers

    def check_field_answer(self, answer: spec.Entry, field: spec.Field) -> Iterator[Refusal]:
        if field.editable:
            reader = f"The edit form of the field '{answer.name}'"
            yield from self.workflow_check.check_empty_items(
                self, "", answer.name, [self.step], reader
            )
        if answer.fields:
            yield self.refuse(
                "",
                f"The output '{answer.name}' gives a list of objects. No field holds "
                "a list of objects. Give the output another name.",
            )
        elif not (field.many and answer.held_type == field.held_type):
            yield self.refuse_shape(
                answer, "Give the field 'many: true' and the type of the output"
            )

    def check_for_each(self) -> Iterator[Refusal]:
        [(name, text)] = self.step.for_each.items()
        if self.step_file:
            yield self.refuse(
                "forEach",
                "Only a 'uses' step on a Workflow file takes 'forEach'. Remove 'forEach'.",
            )
        elif self.used_file and name not in {entry.name for entry in self.used_file.inputs}:
            yield self.refuse(
                "forEach",
                f"The Workflow file '{self.step.uses}' has no input '{name}'. Name one of "
                "its inputs.",
            )
        yield from self.check_template(text, f"forEach.{name}")
