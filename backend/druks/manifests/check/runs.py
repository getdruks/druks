from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from itertools import pairwise
from typing import TYPE_CHECKING

from druks.manifests import field_types, spec
from druks.manifests.exceptions import Refusal

from .base import WorkflowPartCheck
from .template import OnEventCheck

if TYPE_CHECKING:
    from .workflow import BaseWorkflowCheck


class RunsCheck(WorkflowPartCheck):
    """The check of ``runs``. A run must show only to the people who can see what it is about."""

    def list_refusals(self) -> Iterator[Refusal]:
        for change in self.runs.on_record_change:
            yield from self.check_record_change(change)
        yield from self.check_finished_names()
        yield from self.check_events()
        yield from self.check_circle()
        yield from self.check_schedule()
        yield from self.check_skip_unchanged()
        yield from self.check_overlap()

    def check_record_change(self, change: str) -> Iterator[Refusal]:
        record, records = self.record, self.records
        name, _, field_name = change.partition(".")
        if field_name and name in records:
            yield from self.check_stored_field(records[name], field_name, "runs.onRecordChange")

        types = {field.type for field in self.fields.values()}
        known_types = {
            None,
            *field_types.FieldType.by_key,
            *records,
            *self.installation.secret_fields,
        }
        # A field with an unknown type takes its own refusal, and it can be the link.
        may_link = name in types or not types <= known_types

        if name != record.name and record.holds_a_sign_in(records):
            yield self.refuse(
                "runs.onRecordChange",
                f"The workflow '{self.workflow.name}' runs 'onRecordChange' on '{name}', and the "
                f"rows of '{record.name}' hold a sign-in. Any person who can use the app "
                f"changes a '{name}', and a run on a sign-in must be the run of the person "
                f"who signed in. Name only '{record.name}', or use another record.",
            )
        elif name not in records:
            yield self.refuse(
                "runs.onRecordChange",
                f"'{name}' names no record of the app. Name one of its records.",
            )
        elif field_name and field_name not in records[name].fields_by_name:
            yield self.refuse(
                "runs.onRecordChange",
                f"The record '{name}' has no field '{field_name}'. Name a field of '{name}'.",
            )
        elif field_name and name in self.runs.on_record_change:
            yield self.refuse(
                "runs.onRecordChange",
                f"'{name}' includes each field of '{name}'. Remove '{name}' or '{change}'.",
            )
        elif name != record.name and not may_link:
            yield self.refuse(
                "runs.onRecordChange",
                f"The workflow '{self.workflow.name}' works on '{record.name}', and "
                f"'{record.name}' does not link to '{name}', so no change of a '{name}' "
                f"reaches a row. Give '{record.name}' a field typed with '{name}', or "
                f"remove '{change}' from 'onRecordChange'.",
            )

    def check_finished_names(self) -> Iterator[Refusal]:
        for name in self.runs.on_workflow_finished:
            if name not in self.installation.workflows and name not in self.workflow_check.named:
                yield self.refuse(
                    "runs.onWorkflowFinished",
                    f"'{name}' names no workflow. Name a Workflow file, or a workflow of "
                    "this file.",
                )

    def check_events(self) -> Iterator[Refusal]:
        record = self.record
        record_key = record and record.key_field
        inputs = {entry.name for entry in self.workflow.inputs}
        yield from OnEventCheck(self, "runs.onEvent", self.runs.on_event).list_refusals()
        for name, run in self.runs.on_event.items():
            if name not in self.installation.events:
                continue
            place = f"runs.onEvent.{name}"
            is_sign_in_event = name in self.workflow_check.sign_in_events

            if run.actor and name not in self.installation.webhook_events:
                yield self.refuse(
                    f"{place}.actor",
                    "Only an event from a webhook takes 'actor'. Remove 'actor'.",
                )
            if run.subject and not record and not is_sign_in_event:
                yield self.refuse(
                    f"{place}.subject",
                    "'subject' needs a workflow with a record, or the event of a watcher "
                    "on a sign-in. Remove 'subject'.",
                )
            # check_events_of_people refuses a record on the event of a watcher on a sign-in.
            elif record and not is_sign_in_event:
                if not record_key:
                    yield self.refuse(
                        place,
                        f"The record '{record.name}' has no key. Give it a field with "
                        "'key: true' so the event can name a row.",
                    )
                elif not run.subject and record_key.name not in self.installation.events[name]:
                    yield self.refuse(
                        place,
                        f"The event '{name}' has no field with the name of the key of "
                        f"the record '{record.name}', so it finds no record to work "
                        f"on. Use 'subject' to give the key '{record_key.name}' of the row.",
                    )
            for entry in run.inputs:
                if entry not in inputs:
                    yield self.refuse(
                        f"{place}.inputs",
                        f"The workflow '{self.workflow.name}' has no input '{entry}'. "
                        "Name an input of the workflow.",
                    )
                elif entry in self.fields:
                    yield self.refuse(
                        f"{place}.inputs.{entry}",
                        f"The workflow '{self.workflow.name}' reads '{entry}' from the row of "
                        f"'{record.name}'. Remove the line from 'inputs'.",
                    )

    def check_circle(self) -> Iterator[Refusal]:
        circle = self.installation.start_circle
        # One circle makes one refusal, on its first workflow.
        if circle and circle[0] == self.workflow_check.run_kind:
            chain = ", ".join(f"'{first}' starts '{second}'" for first, second in pairwise(circle))
            yield self.refuse(
                "runs",
                f"These workflows start each other with no end: {chain}. Remove one "
                "of these starts from 'onRecordChange' or 'onWorkflowFinished', or one "
                "of the 'uses' steps that call a Workflow file.",
            )

    def check_schedule(self) -> Iterator[Refusal]:
        schedule = self.runs.on_schedule
        field = self.fields.get(schedule)
        is_time_field = field and field.type == "time"
        if self.runs.time_field and not is_time_field:
            yield self.refuse(
                "runs.onSchedule",
                f"'{schedule}' is neither a cron nor a 'time' field of the record. Use a "
                "cron of five fields, such as '0 9 * * *', or the name of a 'time' field.",
            )
        elif field and field.many:
            yield self.refuse(
                "runs.onSchedule",
                f"The field '{schedule}' holds more than one time, and a run starts at "
                "one time. Remove 'many' from the field, or name another 'time' field.",
            )
        elif self.runs.cron:
            yield from self.check_date(schedule)

    def check_skip_unchanged(self) -> Iterator[Refusal]:
        if not self.runs.skip_unchanged:
            return
        if not self.runs.cron:
            yield self.refuse(
                "runs.skipUnchanged",
                f"The workflow '{self.workflow.name}' has 'skipUnchanged' and no cron in "
                "'onSchedule'. Only the tick of a cron skips a row. Add a cron to "
                "'onSchedule', or remove 'skipUnchanged'.",
            )
        elif not any(
            field.get_type(self.records).tells_change and not field.many
            for field in self.fields.values()
        ):
            changing_types = [
                name
                for name, field_type in field_types.FieldType.by_key.items()
                if field_type.tells_change
            ]
            yield self.refuse(
                "runs.skipUnchanged",
                f"The workflow '{self.workflow.name}' has 'skipUnchanged', and no field of its "
                "record tells whether a row changed. Only a field of the type "
                f"{', '.join(map(repr, changing_types))} does. Give the record "
                "such a field, or remove 'skipUnchanged'.",
            )

    def check_overlap(self) -> Iterator[Refusal]:
        """A row and a sign-in have one going run of a workflow at a time already."""
        # False is a setting. Only a file with no 'overlap' sets nothing.
        # ast-grep-ignore: rule-2
        if self.runs.overlap is None:
            return
        if self.record:
            yield self.refuse(
                "runs.overlap",
                f"The workflow '{self.workflow.name}' works on the record '{self.record.name}', "
                "and a row has one going run of a workflow at a time. Remove 'overlap'.",
            )
        elif self.workflow_check.sign_in_events.keys() & self.runs.on_event:
            yield self.refuse(
                "runs.overlap",
                f"The workflow '{self.workflow.name}' works on the sign-in of a person, and a "
                "sign-in has one going run of a workflow at a time. Remove 'overlap'.",
            )

    def check_finished(self) -> Iterator[Refusal]:
        record, workflow = self.record, self.workflow
        workflow_files = self.installation.workflows
        for name in self.runs.on_workflow_finished:
            # A name of a workflow of the file means that workflow, and else a
            # Workflow file, which has no record.
            finished_workflow = self.workflow_check.named.get(name) or workflow_files.get(name)
            # check_finished_names refuses a name of no workflow.
            if not finished_workflow:
                continue
            if record:
                # Druks starts the new run on the row of the finished one.
                if finished_workflow.record != record.name:
                    other_name = finished_workflow.record
                    other = f"'{other_name}'" if other_name else "no record"
                    yield self.refuse(
                        "runs.onWorkflowFinished",
                        f"The workflow '{workflow.name}' works on '{record.name}' and runs "
                        f"after '{name}', which works on {other}. Druks cannot tell which "
                        f"'{record.name}' the new run works on. Name a workflow on "
                        f"'{record.name}', or remove the record of '{workflow.name}'.",
                    )
                continue
            finished_record = self.records.get(finished_workflow.record)
            if finished_record and finished_record.holds_a_sign_in(self.records):
                yield self.refuse(
                    "runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' has no record and runs after "
                    f"'{name}', whose rows of '{finished_record.name}' hold a sign-in. A run "
                    "with no record shows to each person who can use the app, and it "
                    "would get the values of the run of the person who signed in. Give "
                    f"'{workflow.name}' the record '{finished_record.name}', or remove "
                    f"'{name}' from 'onWorkflowFinished'.",
                )
            if self.installation.is_on_sign_in(finished_workflow):
                yield self.refuse(
                    "runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' runs after '{name}', and each run of "
                    f"'{name}' is on the sign-in of a person. A run of '{workflow.name}' "
                    "shows to more people, and it would get the values of the run of the "
                    f"person who signed in. Remove '{name}' from 'onWorkflowFinished', and "
                    f"do the work in a step of '{name}'.",
                )

    def check_events_of_people(self) -> Iterator[Refusal]:
        """A run on a sign-in is the run of the person who signed in, and each other run of an
        App file shows to each person who can use the app. So only a workflow with no record
        takes the event of a watcher on a sign-in, and nothing else starts it."""
        record, workflow, runs = self.record, self.workflow, self.runs
        taken = [name for name in runs.on_event if name in self.workflow_check.sign_in_events]
        services = sorted({self.workflow_check.sign_in_events[name].watches for name in taken})
        if taken:
            yield from self.check_starts_on_sign_in(taken, services)
        if not record and runs.on_event:
            for index, entry in enumerate(workflow.inputs):
                if entry.type in self.installation.sign_in_services and entry.type not in services:
                    yield self.refuse(
                        f"inputs.{index}.type",
                        f"The workflow '{workflow.name}' runs 'onEvent', and its input "
                        f"'{entry.name}' is typed with the service '{entry.type}'. Only "
                        f"the event of a watcher on a sign-in to '{entry.type}' gives a "
                        "sign-in. Take the event of such a watcher, or remove the input.",
                    )
        # The event of a watcher on a sign-in takes the refusal above.
        if self.workflow_check.record_holds_a_sign_in and len(taken) < len(runs.on_event):
            yield self.refuse(
                "runs.onEvent",
                f"The workflow '{workflow.name}' runs 'onEvent', and the rows of "
                f"'{record.name}' hold a sign-in. An event starts its runs as the person of "
                "the delivery or the default account, and a run on a sign-in must be the "
                "run of the person who signed in. Remove 'onEvent', or use another record.",
            )

    def check_starts_on_sign_in(self, taken: list[str], services: list[str]) -> Iterator[Refusal]:
        """``services`` are what the watchers of the events ``taken`` watch."""
        workflow, runs = self.workflow, self.runs
        events = f"{', '.join(taken)}, of a watcher on each sign-in to {', '.join(services)}"
        if self.record:
            yield self.refuse(
                "runs.onEvent",
                f"The workflow '{workflow.name}' runs 'onEvent' on {events}, and it has the "
                f"record '{self.record.name}'. A run on such an event is a run on the sign-in. "
                f"Remove 'record' from '{workflow.name}', and give it one input typed with "
                f"'{services[0]}'.",
            )
            return
        sign_in_inputs = [entry for entry in workflow.inputs if entry.type in services]
        if len(services) > 1 or len(sign_in_inputs) != 1:
            yield self.refuse(
                "runs.onEvent",
                f"The workflow '{workflow.name}' runs 'onEvent' on {events}, and it has "
                f"{len(sign_in_inputs)} inputs typed with such a service. A run on such an "
                "event is a run on the sign-in. Take the events of watchers on one "
                f"service, and give '{workflow.name}' one input typed with that service, "
                "which holds the sign-in.",
            )
        starts = {
            "onDemand": runs.on_demand,
            "onSchedule": runs.on_schedule,
            "onWorkflowFinished": runs.on_workflow_finished,
        }
        other_starts = [key for key, value in starts.items() if value]
        other_starts += [f"onEvent.{name}" for name in runs.on_event if name not in taken]
        if other_starts:
            yield self.refuse(
                "runs",
                f"The workflow '{workflow.name}' runs 'onEvent' on {events}, so each "
                "run of it is on a sign-in, and only such an event gives one. Remove "
                f"{', '.join(other_starts)}, or move them to another workflow.",
            )


@dataclass(frozen=True)
class EventStart:
    """A start of a workflow by one event. ``how`` and ``removal`` are words for a refusal:
    how the event starts the workflow, and what the author can remove. ``values`` holds the
    names that the start gives. ``takes_lines`` is False for a start through a row that the
    event saves, where no line of ``inputs`` can give a value."""

    event: str
    how: str
    removal: str
    values: set[str]
    agent_inputs: set[str]
    takes_lines: bool

    def explain(self, name: str, fix: str, agent_fix: str = "") -> tuple[str, str]:
        """The reason why the start does not give the input ``name``, and the fix.
        ``agent_fix`` replaces ``fix`` for an agent that no line of the event can give."""
        if name not in self.agent_inputs:
            return f"The event has no field '{name}'", fix
        reason = "An event gives an agent only through a line of 'inputs'"
        if self.takes_lines:
            return reason, f"Give '{name}' a line in the 'inputs' of the event"
        return reason, agent_fix or fix


class StartsCheck(WorkflowPartCheck):
    """A start fills an input from the names that it gives, and the row fills an input named
    like a field. A start that cannot fill a required input or a need never runs the
    workflow."""

    def __init__(self, workflow_check: "BaseWorkflowCheck") -> None:
        super().__init__(workflow_check)
        self.no_field = f", which is no field of '{self.record.name}'" if self.record else ""
        self.the_workflow = f"The workflow '{self.workflow.name}'"

    @cached_property
    def required_inputs(self) -> list[tuple[str, spec.Input]]:
        """Each required input that no row fills, with its place."""
        return [
            (f"inputs.{index}", entry)
            for index, entry in enumerate(self.workflow.inputs)
            if entry.is_required and entry.name not in self.fields
        ]

    @cached_property
    def input_needs(self) -> list[tuple[str, str]]:
        """Each need that an input fills and no row does, with the name of that input."""
        unfilled_inputs = {entry.name for entry in self.workflow.inputs} - self.fields.keys()
        needs = [(need, need.split(".")[0]) for need in self.workflow.needs]
        return [(need, input_name) for need, input_name in needs if input_name in unfilled_inputs]

    @cached_property
    def row_inputs(self) -> set[str]:
        """The required inputs that hold rows when the workflow runs ``onRecordAdd``. The add
        form takes no rows."""
        if not self.runs.on_record_add:
            return set()
        return {entry.name for _, entry in self.required_inputs if entry.lists_rows(self.records)}

    @cached_property
    def agent_inputs(self) -> set[str]:
        """An event gives an agent only through a line of ``inputs``, never by name."""
        return {
            entry.name
            for entry in self.workflow.inputs
            if not entry.get_type(self.records).is_filled_by_name
        }

    def list_refusals(self) -> Iterator[Refusal]:
        for place, entry in self.required_inputs:
            if entry.name in self.row_inputs:
                yield self.refuse(
                    place,
                    f"{self.the_workflow} runs 'onRecordAdd' and requires the input "
                    f"'{entry.name}', which holds rows of '{entry.type}'. The add takes no "
                    "rows, so no add can start the workflow. Make the input optional, or "
                    "remove 'onRecordAdd'.",
                )
        # When a start gives no inputs, only that start is refused, so that each input and
        # each need has one refusal.
        scheduled_field = self.fields.get(self.runs.on_schedule)
        if self.runs.on_record_change:
            yield from self.check_start_with_no_inputs("onRecordChange", "change")
        elif self.runs.cron:
            yield from self.check_start_with_no_inputs("onSchedule", "tick")
        elif scheduled_field and scheduled_field.type == "time":
            yield from self.check_start_with_no_inputs("onSchedule", "start at the time")
        else:
            starts = self.list_event_starts()
            yield from self.check_inputs(starts)
            yield from self.check_needs(starts)

    def check_start_with_no_inputs(self, word: str, start: str) -> Iterator[Refusal]:
        """``word`` is the key of ``runs``, and ``start`` is what the refusal calls such a
        start."""
        for place, entry in self.required_inputs:
            if entry.name not in self.row_inputs:
                yield self.refuse(
                    place,
                    f"{self.the_workflow} runs '{word}' and requires the input "
                    f"'{entry.name}'{self.no_field}. A {start} gives no inputs, so no {start} "
                    "can start the workflow. Make the input optional, or remove "
                    f"'{word}'.",
                )
        for need, input_name in self.input_needs:
            yield self.refuse(
                "needs",
                f"{self.the_workflow} runs '{word}' and needs '{need}' from the input "
                f"'{input_name}'{self.no_field}. A {start} gives no inputs, so the need is always "
                f"empty, and no {start} starts the workflow. Need a field of the "
                "record, or remove the need.",
            )

    def list_event_starts(self) -> list[EventStart]:
        """The starts by an event that exists. One event can start the workflow twice: itself,
        and through the row that it saves."""
        runs, record = self.runs, self.record
        starts = [
            EventStart(
                event=event,
                how=f"runs 'onEvent' on '{event}'",
                removal=f"remove '{event}' from 'onEvent'",
                values=self.list_event_values(event) | run.inputs.keys(),
                agent_inputs=self.agent_inputs,
                takes_lines=True,
            )
            for event, run in runs.on_event.items()
            if event in self.installation.events
        ]
        if runs.on_record_add and record.saves:
            starts += [
                EventStart(
                    event=event,
                    how=f"runs 'onRecordAdd' on '{record.name}', which the event '{event}' saves,",
                    removal=f"remove '{event}' from the 'saves' of '{record.name}'",
                    values=self.list_event_values(event),
                    agent_inputs=self.agent_inputs,
                    takes_lines=False,
                )
                for event in record.saves.on_event
                if event in self.installation.events
            ]
        return starts

    def list_event_values(self, event: str) -> set[str]:
        values = self.installation.events[event] - self.agent_inputs
        if event in self.workflow_check.sign_in_events:
            service = self.workflow_check.sign_in_events[event].watches
            values |= {entry.name for entry in self.workflow.inputs if entry.type == service}
        return values

    def check_inputs(self, starts: list[EventStart]) -> Iterator[Refusal]:
        for place, entry in self.required_inputs:
            if self.runs.on_workflow_finished:
                # This refusal covers each other start of the input.
                yield self.refuse(
                    place,
                    f"{self.the_workflow} runs 'onWorkflowFinished' and requires the input "
                    f"'{entry.name}'{self.no_field}. A finished run can leave any value empty. "
                    "Make the input optional, and name it in 'needs' when the workflow "
                    "cannot run without it.",
                )
                continue
            for start in starts:
                # The refusal of the add covers an input that holds rows.
                is_covered = entry.name in self.row_inputs and not start.takes_lines
                if entry.name not in start.values and not is_covered:
                    reason, fix = start.explain(entry.name, "Make the input optional")
                    yield self.refuse(
                        place,
                        f"{self.the_workflow} {start.how} and requires the input '{entry.name}'"
                        f"{self.no_field}. {reason}, so no '{start.event}' can start the "
                        f"workflow. {fix}, or {start.removal}.",
                    )

    def check_needs(self, starts: list[EventStart]) -> Iterator[Refusal]:
        for start in starts:
            for need, input_name in self.input_needs:
                if input_name not in start.values:
                    reason, fix = start.explain(
                        input_name,
                        "Need a field of the record or of the event",
                        "Need a field of the record",
                    )
                    yield self.refuse(
                        "needs",
                        f"{self.the_workflow} {start.how} and needs '{need}' from the input "
                        f"'{input_name}'{self.no_field}. {reason}, so the need is always empty, "
                        f"and no '{start.event}' starts the workflow. {fix}, or remove the need.",
                    )
