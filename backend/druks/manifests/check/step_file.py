"""The Step files."""

from collections.abc import Iterator
from functools import cached_property

from druks.manifests import constants, spec
from druks.manifests.exceptions import Refusal

from .base import FileCheck
from .box import BoxCheck
from .entry import InputCheck, OutputCheck
from .instruction import PromptCheck
from .template import ValueTemplateCheck


class StepFileCheck(FileCheck, BoxCheck, PromptCheck):
    # A Step file can ask for the repository of its caller. The check of the ``uses`` step
    # refuses a caller with none.
    has_repository = True

    @property
    def step(self) -> spec.Step:
        return self.manifest

    @cached_property
    def sign_ins(self) -> dict[str, str]:
        return {
            entry.name: entry.type
            for entry in self.step.inputs
            if entry.type in self.installation.sign_in_services
        }

    def check_contents(self) -> Iterator[Refusal]:
        step = self.step
        inputs = InputCheck.list_checks(self, "inputs", step.inputs)
        outputs = OutputCheck.list_checks(self, "outputs", step.outputs)
        # A Step file has no record, and it reads only its inputs.
        uses = [(None, constants.FACTS | {entry.name for entry in step.inputs})]
        for check in [*inputs, *outputs]:
            yield from check.check_no_file("a Step file")
        for check in [*inputs, *outputs]:
            yield from check.check_value()
            if not check.entry.is_typed:
                yield check.refuse(
                    "",
                    f"'{check.entry.name}' has only a name. Each workflow that uses a Step "
                    "file has its own record, so no field gives the type. Give it a "
                    "'type', 'choices' or 'fields'.",
                )
        for check in inputs:
            yield from check.check_sign_in()
            if check.entry.is_typed:
                yield from check.check_default(check.entry)
        for check in outputs:
            yield from check.check_sign_in({})
            if check.entry.value:
                yield from check.check_templates(check.entry, uses)
        yield from self.check_secrets()
        yield from self.check_access()
        if step.prompt:
            yield from ValueTemplateCheck(self, "prompt", step.prompt, uses).list_refusals()
            yield from self.check_documents(step, [])
        yield from self.check_script()
