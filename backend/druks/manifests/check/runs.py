"""What starts a workflow, and whether that start can run it."""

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
    from .workflow import WorkflowCheck


class RunsCheck(WorkflowPartCheck):
    """The check of ``runs`` of one workflow: each start names something that exists, and each
    run shows only to the people who can see what it is about."""

    def list_refusals(self) -> Iterator[Refusal]:
        for change in self.runs.on_record_change:
            yield from self.check_record_change(change)
        yield from self.check_finished_names()
        yield from self.check_events()
        yield from self.check_circle()
        yield from self.check_schedule()
        yield from self.check_skip_unchanged()

    def check_record_change(self, change: str) -> Iterator[Refusal]:
        """``change`` names a record, or one field of it, whose change reaches a row of the
        record of the workflow."""
        record, records = self.record, self.records
        name, _, field_name = change.partition(".")
        if field_name and name in records:
            yield from self.check_stored_field(records[name], field_name, "runs.onRecordChange")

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
        # A field with an unknown type takes its own refusal, and it can be the link.
        elif (
            name != record.name
            and not any(field.type == name for field in self.fields.values())
            and all(
                field.type in {None, *field_types.TYPES, *records, *self.installation.secret_fields}
                for field in self.fields.values()
            )
        ):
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
        """Each event exists and finds its row, and its templates fill inputs of the
        workflow."""
        record = self.record
        record_key = record and record.key_field
        inputs = {entry.name for entry in self.workflow.inputs}
        yield from OnEventCheck(self, "runs.onEvent", self.runs.on_event).list_refusals()
        for name, run in self.runs.on_event.items():
            if name not in self.installation.events:
                continue
            place = f"runs.onEvent.{name}"

            if run.actor and name not in self.installation.webhook_events:
                yield self.refuse(
                    f"{place}.actor",
                    "Only an event from a webhook takes 'actor'. Remove 'actor'.",
                )
            if run.subject and not record and name not in self.workflow_check.sign_in_events:
                yield self.refuse(
                    f"{place}.subject",
                    "'subject' needs a workflow with a record, or the event of a watcher "
                    "on a sign-in. Remove 'subject'.",
                )
            elif record and name not in self.workflow_check.sign_in_events:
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
        """The first workflow of the circle of starts of the installation takes the refusal
        of the circle."""
        circle = self.installation.start_circle
        if circle and circle[0] == self.workflow_check.run_kind:
            # Each workflow of the circle starts the next one, and the last is the first.
            chain = ", ".join(f"'{first}' starts '{second}'" for first, second in pairwise(circle))
            yield self.refuse(
                "runs",
                f"These workflows start each other with no end: {chain}. Remove one "
                "of these starts from 'onRecordChange' or 'onWorkflowFinished', or one "
                "of the 'uses' steps that call a Workflow file.",
            )

    def check_schedule(self) -> Iterator[Refusal]:
        schedule, fields = self.runs.on_schedule, self.fields
        if self.runs.time_field and not (schedule in fields and fields[schedule].type == "time"):
            yield self.refuse(
                "runs.onSchedule",
                f"'{schedule}' is neither a cron nor a 'time' field of the record. Use a "
                "cron of five fields, such as '0 9 * * *', or the name of a 'time' field.",
            )
        elif schedule in fields and fields[schedule].many:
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
            changing = [name for name, each in field_types.TYPES.items() if each.tells_change]
            yield self.refuse(
                "runs.skipUnchanged",
                f"The workflow '{self.workflow.name}' has 'skipUnchanged', and no field of its "
                "record tells whether a row changed. Only a field of the type "
                f"{', '.join(map(repr, changing))} does. Give the record "
                "such a field, or remove 'skipUnchanged'.",
            )

    def check_finished(self) -> Iterator[Refusal]:
        """A run that starts after another one works on the row of that one."""
        record, workflow = self.record, self.workflow
        workflow_files = self.installation.workflows
        for name in self.runs.on_workflow_finished:
            finished = self.workflow_check.named.get(name)
            # A name of a workflow of the file means that workflow, and else a
            # Workflow file, which has no record.
            finished_record = finished.record if finished else None
            if record and (finished or name in workflow_files) and finished_record != record.name:
                other = f"'{finished_record}'" if finished_record else "no record"
                yield self.refuse(
                    "runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' works on '{record.name}' and runs "
                    f"after '{name}', which works on {other}. Druks cannot tell which "
                    f"'{record.name}' the new run works on. Name a workflow on "
                    f"'{record.name}', or remove the record of '{workflow.name}'.",
                )
            holder = self.records.get(finished_record)
            if not record and holder and holder.holds_a_sign_in(self.records):
                yield self.refuse(
                    "runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' has no record and runs after "
                    f"'{name}', whose rows of '{finished.record}' hold a sign-in. A run "
                    "with no record shows to each person who can use the app, and it "
                    "would get the values of the run of the person who signed in. Give "
                    f"'{workflow.name}' the record '{finished.record}', or remove '{name}' "
                    "from 'onWorkflowFinished'.",
                )
            followed = finished or workflow_files.get(name)
            if not record and followed and self.installation.is_on_sign_in(followed):
                yield self.refuse(
                    "runs.onWorkflowFinished",
                    f"The workflow '{workflow.name}' runs after '{name}', and each run of "
                    f"'{name}' is on the sign-in of a person. A run of '{workflow.name}' "
                    "shows to more people, and it would get the values of the run of the "
                    f"person who signed in. Remove '{name}' from 'onWorkflowFinished', and "
                    f"do the work in a step of '{name}'.",
                )

    def check_events_of_people(self) -> Iterator[Refusal]:
        """A run on a sign-in is the run of the person who signed in, and each other run
        of an App file shows to each person who can use the app. A workflow with no
        record takes the event of a watcher on a sign-in. Each run of it is on the sign-in
        of the event, which its one input typed with the service holds, and nothing else
        starts it."""
        record, workflow, runs = self.record, self.workflow, self.runs
        taken = [name for name in runs.on_event if name in self.workflow_check.sign_in_events]
        services = sorted({self.workflow_check.sign_in_events[name].watches for name in taken})
        events = f"{', '.join(taken)}, of a watcher on each sign-in to {', '.join(services)}"
        if record and taken:
            yield self.refuse(
                "runs.onEvent",
                f"The workflow '{workflow.name}' runs 'onEvent' on {events}, and it has the "
                f"record '{record.name}'. A run on such an event is a run on the sign-in. "
                f"Remove 'record' from '{workflow.name}', and give it one input typed with "
                f"'{services[0]}'.",
            )
        elif taken:
            holders = [entry.name for entry in workflow.inputs if entry.type in services]
            if len(services) > 1 or len(holders) != 1:
                yield self.refuse(
                    "runs.onEvent",
                    f"The workflow '{workflow.name}' runs 'onEvent' on {events}, and it has "
                    f"{len(holders)} inputs typed with such a service. A run on such an "
                    "event is a run on the sign-in. Take the events of watchers on one "
                    f"service, and give '{workflow.name}' one input typed with that service, "
                    "which holds the sign-in.",
                )
            others = [
                *(["onDemand"] if runs.on_demand else []),
                *(["onSchedule"] if runs.on_schedule else []),
                *(["onWorkflowFinished"] if runs.on_workflow_finished else []),
                *(f"onEvent.{name}" for name in runs.on_event if name not in taken),
            ]
            if others:
                yield self.refuse(
                    "runs",
                    f"The workflow '{workflow.name}' runs 'onEvent' on {events}, so each "
                    "run of it is on a sign-in, and only such an event gives one. Remove "
                    f"{', '.join(others)}, or move them to another workflow.",
                )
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


@dataclass(frozen=True)
class EventStart:
    """A start of a workflow by one event. ``how`` says in words how the event starts the
    workflow, and ``removal`` what the author can do against it. ``values`` holds the names
    that the start gives, and ``agent_inputs`` the inputs of the workflow that hold an agent.
    With ``takes_lines``, a line in the ``inputs`` of the event can give another value: the
    event starts the workflow itself, and not through a row that it saves."""

    event: str
    how: str
    removal: str
    values: set[str]
    agent_inputs: set[str]
    takes_lines: bool

    def explain(self, name: str, fix: str, agent_fix: str) -> tuple[str, str]:
        """Why the start does not give the input ``name``, and what the author can do:
        ``fix``, or ``agent_fix`` for an agent that no line of the event can give."""
        if name not in self.agent_inputs:
            return f"The event has no field '{name}'", fix
        reason = "An event gives an agent only through a line of 'inputs'"
        if self.takes_lines:
            return reason, f"Give '{name}' a line in the 'inputs' of the event"
        return reason, agent_fix


class StartsCheck(WorkflowPartCheck):
    """A start fills an input from the names that it gives, and the row fills an input named
    like a field. The check refuses each required input and each need that a start of the
    workflow cannot fill, because that start then never runs the workflow."""

    def __init__(self, workflow_check: "WorkflowCheck") -> None:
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
        """Each need that an input fills, with the name of the input. A need reads its first
        name, and only an input that is no field can be empty."""
        unfilled_inputs = {entry.name for entry in self.workflow.inputs} - self.fields.keys()
        needs = [(need, need.split(".")[0]) for need in self.workflow.needs]
        return [(need, first) for need, first in needs if first in unfilled_inputs]

    @cached_property
    def row_inputs(self) -> set[str]:
        """The required inputs that hold rows, which the add form does not give."""
        if not self.runs.on_record_add:
            return set()
        return {entry.name for _, entry in self.required_inputs if entry.lists_rows(self.records)}

    @cached_property
    def agent_inputs(self) -> set[str]:
        """The inputs that hold an agent. An event gives an agent only through a line of
        ``inputs``, never by name."""
        return {entry.name for entry in self.workflow.inputs if entry.type == "agent"}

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
        # A start with no inputs takes the refusal alone, so that an input or a need is one
        # line.
        schedule = self.fields.get(self.runs.on_schedule)
        if self.runs.on_record_change:
            yield from self.check_start_with_no_inputs("onRecordChange", "change")
        elif self.runs.cron:
            yield from self.check_start_with_no_inputs("onSchedule", "tick")
        elif schedule and schedule.type == "time":
            yield from self.check_start_with_no_inputs("onSchedule", "start at the time")
        else:
            starts = self.list_event_starts()
            yield from self.check_inputs(starts)
            yield from self.check_needs(starts)

    def check_start_with_no_inputs(self, word: str, start: str) -> Iterator[Refusal]:
        """A change, a tick and a start at a time give no inputs. ``word`` is the key of
        ``runs``, and ``start`` what the author calls such a start."""
        for place, entry in self.required_inputs:
            if entry.name not in self.row_inputs:
                yield self.refuse(
                    place,
                    f"{self.the_workflow} runs '{word}' and requires the input "
                    f"'{entry.name}'{self.no_field}. A {start} gives no inputs, so no {start} "
                    "can start the workflow. Make the input optional, or remove "
                    f"'{word}'.",
                )
        for need, first in self.input_needs:
            yield self.refuse(
                "needs",
                f"{self.the_workflow} runs '{word}' and needs '{need}' from the input "
                f"'{first}'{self.no_field}. A {start} gives no inputs, so the need is always "
                f"empty, and no {start} starts the workflow. Need a field of the "
                "record, or remove the need.",
            )

    def list_event_starts(self) -> list[EventStart]:
        """The starts by an event that exists. The same event can start the workflow twice:
        itself, and through the row that it saves."""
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
        """The inputs that ``event`` gives by name. The event of a watcher on a sign-in also
        gives the input typed with its service."""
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
                    fix = "Make the input optional"
                    reason, fix = start.explain(entry.name, fix, fix)
                    yield self.refuse(
                        place,
                        f"{self.the_workflow} {start.how} and requires the input '{entry.name}'"
                        f"{self.no_field}. {reason}, so no '{start.event}' can start the "
                        f"workflow. {fix}, or {start.removal}.",
                    )

    def check_needs(self, starts: list[EventStart]) -> Iterator[Refusal]:
        for start in starts:
            for need, first in self.input_needs:
                if first not in start.values:
                    reason, fix = start.explain(
                        first,
                        "Need a field of the record or of the event",
                        "Need a field of the record",
                    )
                    yield self.refuse(
                        "needs",
                        f"{self.the_workflow} {start.how} and needs '{need}' from the input "
                        f"'{first}'{self.no_field}. {reason}, so the need is always empty, and "
                        f"no '{start.event}' starts the workflow. {fix}, or remove the need.",
                    )
