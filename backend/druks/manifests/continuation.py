"""The place where a run goes on when a person continues it on the current file."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Self

import pydantic
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from druks.durable.exceptions import ContinueRefusedError
from druks.durable.models import Run, StepResult
from druks.workflows import Workflow

from . import spec

# The parts of a step that say what kind of step it is. Another checkpoint of a step, such as a
# wait for credit, depends on the run.
PARTS = ("actor", "read", "for_each", "", "write", "announce")


@dataclass
class Visit:
    """One pass of a run through the step ``name``. ``start`` is the number of its first
    checkpoint."""

    name: str
    start: int
    parts: list[str] = field(default_factory=list)
    answers: list[dict] = field(default_factory=list)
    # The workflows of the runs that the step started and waited for.
    called: set[str] = field(default_factory=set)
    has_starts: bool = False
    is_ask: bool = False
    is_skipped: bool = False
    has_ended: bool = False
    # A person asked for changes here, so the run went back to an earlier step.
    has_changes: bool = False

    def read(self, part: str, checkpoint: RowMapping) -> None:
        """Take the checkpoint of ``part`` of the step."""
        output = checkpoint["output"]
        if part not in self.parts:
            self.parts.append(part)
        if part in ("actor", "read", "") and checkpoint["is_empty"]:
            self.is_skipped = self.has_ended = True
        elif part == "read":
            self.has_starts = bool(output)
        elif part == "write" and output:
            self.answers.append(output["answer"])
            self.has_ended = output.get("is_ready", True)


class Continuation:
    """The checkpoints of ``run`` beside ``workflow``, the workflow of the current file. The new
    run keeps the checkpoints of the steps that ``run`` finished, and DBOS replays them in
    ``workflow``. So the file must still have these steps, in this order, with outputs that
    their answers fit. The prompt, the script or the condition of such a step can change,
    because the step does not run again."""

    def __init__(
        self, run: Run, workflow: type[Workflow], checkpoints: Sequence[RowMapping]
    ) -> None:
        self.run = run
        self.workflow = workflow
        self.steps: list[spec.WorkflowStep] = workflow.manifest.steps
        # The end of a failed run is no part of its work, and neither is what failed last.
        numbers = [each["function_id"] for each in checkpoints]
        failed = [
            each["function_id"] for each in checkpoints if each["function_name"] == "run.failed"
        ]
        self.end = failed[0] if failed else max(numbers, default=0) + 1
        for checkpoint in reversed(checkpoints):
            if checkpoint["function_id"] == self.end - 1 and checkpoint["is_failed"]:
                self.end -= 1
        self.checkpoints = [each for each in checkpoints if each["function_id"] < self.end]

    @classmethod
    async def of(cls, session: AsyncSession, run: Run, workflow: type[Workflow]) -> Self:
        return cls(run, workflow, await StepResult.list_checkpoints(session, run.id))

    def find_start(self) -> int:
        """The number of the first checkpoint that the new run makes itself: that of the step
        where ``run`` stopped, which the new run does from its start. 1 when ``run`` finished
        no step. Raise ``ContinueRefusedError`` when the file no longer has what ``run`` did."""
        given = {
            name: value
            for name, value in (self.run.input or {}).items()
            if not name.startswith("__")
        }
        try:
            self.workflow._run_input_model.model_validate(given)
        except pydantic.ValidationError as error:
            raise ContinueRefusedError(
                "the current file takes other inputs than the run has: "
                + "; ".join(
                    f"{'.'.join(map(str, detail['loc']))}: {detail['msg']}"
                    for detail in error.errors()
                )
            ) from error
        visits = self._list_visits()
        start = self.end
        if visits and not self._has_ended(visits[-1]):
            start = visits.pop().start
        if not visits:
            return 1
        self._check_beginning(visits[0].start)
        names = [step.name for step in self.steps]
        position = 0
        for visit in visits:
            step = self.steps[position] if position < len(self.steps) else None
            if not step or step.name != visit.name:
                there = f"has the step '{step.name}'" if step else "has no step"
                raise ContinueRefusedError(
                    f"the run finished the step '{visit.name}' where the current file {there}"
                )
            self._check_step(step, visit, is_last=visit is visits[-1] and start == self.end)
            position += 1
            if visit.has_changes:
                if step.request_changes not in names:
                    raise ContinueRefusedError(
                        f"a person asked for changes at the step '{step.name}', which takes no "
                        "request for changes in the current file"
                    )
                position = names.index(step.request_changes)
        return start

    def _list_visits(self) -> list[Visit]:
        prefix = f"{self.run.kind}.step."
        visits: list[Visit] = []
        is_open = False
        for checkpoint in self.checkpoints:
            function_name = checkpoint["function_name"]
            visit = visits[-1] if visits else None
            if function_name.startswith(prefix):
                name, _, part = function_name.removeprefix(prefix).partition(".")
                if not is_open or visit.name != name:
                    visit = Visit(name, checkpoint["function_id"])
                    visits.append(visit)
                    is_open = True
                if part in PARTS and not checkpoint["is_failed"]:
                    visit.read(part, checkpoint)
            elif not is_open:
                continue
            elif function_name == "changes.requested":
                visit.has_changes = visit.has_ended = True
                is_open = False
            elif function_name == "run.running" and "actor" not in visit.parts:
                # The run goes on after the answer of the person.
                visit.is_ask = visit.has_ended = True
            elif (
                checkpoint["child_workflow_id"]
                and function_name != "DBOS.getResult"
                and "write" not in visit.parts
            ):
                visit.called.add(function_name)
        return visits

    def _has_ended(self, visit: Visit) -> bool:
        """Whether the run finished the last step that it began. An approval ends with its
        write, and the answer of the person comes before that."""
        step = next((step for step in self.steps if step.name == visit.name), None)
        if visit.is_ask and step and step.approves and not visit.has_changes:
            return "write" in visit.parts
        return visit.has_ended

    def _check_beginning(self, end: int) -> None:
        """Refuse a file whose run does something else before its first step."""
        manifest = self.workflow.manifest
        kind = self.run.kind
        before = [each for each in self.checkpoints if each["function_id"] < end]
        names = [each["function_name"] for each in before]
        for part, label in (("run.agent", "'agent'"), ("run.repository", "repository")):
            if (f"{kind}.{part}" in names) != (part in vars(self.workflow)):
                raise ContinueRefusedError(f"the current file changes the {label} of the workflow")
        place = names.index(f"{kind}.run.values") if f"{kind}.run.values" in names else 0
        read = before[place]["output"] or {"values": {}}
        new_inputs = [each.name for each in manifest.inputs if each.name not in read["values"]]
        if new_inputs:
            raise ContinueRefusedError(
                f"the current file has the new input {', '.join(new_inputs)}"
            )
        given = self.run.input or {}
        opened = "chat.start_workflow_conversation"
        has_chat = given.get("__conversation_id__") or opened in names[:place]
        opens_chat = manifest.agent and manifest.outputs and not has_chat
        if (opened in names[place:]) != bool(opens_chat and not given.get("__called__")):
            raise ContinueRefusedError("the run tells its outputs to a person in another way now")

    def _check_step(self, step: spec.WorkflowStep, visit: Visit, *, is_last: bool) -> None:
        """Refuse a file whose ``step`` does not do what ``visit`` did. ``is_last`` says that
        the run stopped right after it, for example at its announcement."""
        change = ContinueRefusedError(
            f"the current file has another step '{step.name}' than the run did"
        )
        is_agent = bool(step.instruction) or step.uses in self.workflow.step_instructions
        prefix = f"step.{step.name}"
        parts = {
            name.removeprefix(prefix).removeprefix(".")
            for name in vars(self.workflow)
            if name == prefix or name.startswith(f"{prefix}.")
        }.intersection(PARTS)
        if visit.is_skipped:
            # What a step reads first tells it that it has nothing to do.
            first = [
                part
                for part in ("actor", "read", "")
                if part in parts and not (part == "" and "read" in parts)
            ]
            if visit.parts != first[: len(visit.parts)]:
                raise change
            return
        if is_agent:
            # The call of the agent, which is no method of the step.
            parts.add("")
        recorded = set(visit.parts)
        missing = parts - recorded
        if "for_each" in missing and not visit.has_starts:
            missing.remove("for_each")
        if is_last:
            missing.discard("announce")
        if visit.has_changes:
            missing.discard("write")
        if missing or recorded - parts or visit.is_ask != bool(step.ask):
            raise change
        is_call = step.uses and not is_agent and "read" in parts
        if visit.called != ({step.uses} if is_call and visit.has_starts else set()):
            raise change
        model = self.workflow.answer_models[step.name]
        names = {each.alias for each in model.model_fields.values()}
        for answer in visit.answers:
            try:
                model.model_validate({name: answer[name] for name in answer if name in names})
            except pydantic.ValidationError as error:
                fields = {str(detail["loc"][0]) for detail in error.errors() if detail["loc"]}
                raise ContinueRefusedError(
                    f"what the step '{step.name}' gave does not fit its outputs in the current "
                    f"file: {', '.join(sorted(fields))}"
                ) from error
