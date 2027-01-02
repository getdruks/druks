from collections.abc import Sequence
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.apps import App
from druks.catalog import Catalog
from druks.core.utils.time import format_time
from druks.durable.enums import ACTIVE_STATES, STOPPED_STATES, RunState
from druks.durable.models import AgentCall, Run
from druks.durable.schemas import SubjectStatus
from druks.events.models import Event
from druks.prompts.resolver import render_text

from . import cells, constants, schemas, spec
from .app_page import AppPage, get_first_paragraph, get_header_controls
from .datastructures import BodyEntry
from .exceptions import StartRefusedError
from .forms import Connections, StartForms
from .models import RecordRow
from .questions import Question
from .views import ListView

# What a field with no value holds. Zero and False are values.
EMPTY_VALUES = (None, "", [])
# The states in which a card above the content shows the work.
CARD_STATES = (*STOPPED_STATES, RunState.SCHEDULED, RunState.RUNNING)


def is_long(text: str) -> bool:
    """Whether ``text`` needs more room than a fact or the line under a title has."""
    return len(text) > 120 or len(text.splitlines()) > 4


class RowPage(AppPage):
    # The list that the page shows, for the tab of a list.
    list_field: spec.Field | None = None
    is_activity = False

    row: RecordRow
    # Where the work on the row stands, when a workflow works on its record.
    work: SubjectStatus | None
    # What a template reads of the row.
    values: dict
    # Both by the name of the field.
    columns: dict[str, cells.FieldColumn]
    cells: dict[str, ui.Value]

    def __init__(
        self,
        session: AsyncSession,
        app: type[App],
        account: Account | None,
        record: spec.Record,
        row_id: int,
        *,
        view: str | None = None,
        month: date | None = None,
    ) -> None:
        super().__init__(session, app, account)
        self.record = record
        self.row_id = row_id
        self.view_kind = view
        self.month = month
        self.model = self.get_model(record.name)
        self.lists = [field for field in record.fields if field.lists_rows(self.model.records)]
        self.edits = BodyEntry.list_for_edit(record, self.model.records)
        # The fields of ``schemas.RecordPage`` other than its blocks and controls.
        self.page_fields: dict = {"forms": self.forms.options}
        # The fields that stand elsewhere on the page, so the facts do not repeat them.
        self.shown: set[str] = set()
        # The fields of the header. The edit keeps the header, so it does not repeat them.
        self.in_header: set[str] = set()
        # What stands above the content, such as the question.
        self.boxes: list[ui.Block] = []
        # The fields of the numbers. ``edit_metrics`` loses each number that a list or a field
        # of the edit shows.
        self.metric_names: set[str] = set()
        self.edit_metrics: dict[str, ui.Metric] = {}
        self.question_count = 0
        # The run whose question waits.
        self.run: Run | None = None
        self.line_count = 0
        # The last answer to each approval, by the name of its field.
        self.approvals: dict[str, Event] = {}
        self.buttons: dict[str, ui.Action] = {}
        self.disabled: dict[str, str] = {}
        self.links: list[ui.Block] = []
        self.edit: ui.Link | None = None
        self.add: ui.Link | ui.Action | None = None
        self.listing: list[ui.Section] = []
        self.has_wide_list = False
        # Whether the content already offers the main action.
        self.has_main_action = False

    @property
    def arguments(self) -> dict[str, str]:
        return {"row_id": str(self.row.id)}

    @property
    def is_overview(self) -> bool:
        return not self.list_field and not self.is_activity

    @property
    def asks_account(self) -> bool:
        return bool(self.work and self.work.gate and not self.work.waiting_for)

    @property
    def can_retry(self) -> bool:
        return bool(self.work) and self.work.can_retry

    @property
    def has_long_history(self) -> bool:
        # The shell shows only a part of a longer history on Overview.
        return self.line_count > 10

    @property
    def has_tabs(self) -> bool:
        return bool(self.page_fields.get("activity_tab") or self.list_field or len(self.lists) >= 2)

    @property
    def selected_list(self) -> spec.Field | None:
        if self.is_overview and self.lists and not self.has_tabs:
            return self.lists[0]
        return self.list_field

    def get_list_count(self, field: spec.Field) -> int:
        return self.page_fields["tab_counts"][f"{self.row.subject_type}.{field.name}"]

    async def read(self) -> ui.Page:
        visible = self.model.is_visible_to(self.account)
        row = await self.session.scalar(
            select(self.model).where(self.model.id == self.row_id, visible)
        )
        if not row:
            return self.get_missing_page()
        self.row = row
        if self.edits and not self.list_field:
            self.edit = ui.Link(
                self.record.action_label("Edit"),
                page=row.subject_type,
                arguments={**self.arguments, "edit": "1"},
            )
        # Keep this order. Each call reads what earlier calls set, first of all ``work``,
        # ``values`` and the tab counts of the head.
        await self._read_head()
        await self._add_question()
        # After the question: the line goes when it names a field that the question shows.
        self._add_title_line()
        # After the title line: the link adds its field to ``shown``, and that must not
        # remove the line.
        await self._add_site_link()
        # Sets ``activity_tab``, which ``has_tabs`` reads from here on.
        await self._read_activity()
        await self._add_related_work()
        starts = await self._read_starts()
        # After the starts and each other box: the main button depends on both. "Not
        # connected" also replaces the reason that a start gave.
        await self._add_connections(starts)
        await self._read_cells()
        # After each call that adds to ``shown``, and after the cells.
        metrics = await self._read_metrics()
        if self.selected_list:
            # After the connections: an empty tab can take a button from ``buttons``.
            await self._read_list(self.selected_list)
        # Before the controls: the blocks can take a button, the Edit link or the main action.
        blocks = await self.list_blocks(metrics)
        self.page_fields["question_count"] = self.question_count
        self.page_fields["disabled_starts"] = self.disabled
        return schemas.RecordPage(**self.page_fields, controls=self._list_controls(), blocks=blocks)

    async def list_blocks(self, metrics: list[ui.Metrics]) -> list[ui.Block]:
        content = self.listing
        if self.is_activity:
            content = [ui.SubjectActivity(self.row)]
        return [*self.boxes, *metrics, *content]

    def get_missing_page(self) -> ui.Page:
        record = self.record
        controls = []
        parents = []
        if record.name in self.manifest.navigation_record_names:
            link = self.get_list_link(record)
            label = f"Go to {record.get_label_plural()}"
            parents.append(link)
            controls.append(ui.Link(label, page=link.page, tone="primary"))
        text = "It may have been removed, or you may not have access to it."
        return ui.Page(
            f"This {record.get_label()} is not here",
            parents=parents,
            blocks=[ui.EmptyState(text, controls=controls)],
        )

    async def _read_head(self) -> None:
        record = self.record
        row = self.row
        statuses = await self.get_statuses(self.model, [row])
        self.work = statuses.get(row.id)
        values = await self.model.get_row_values(
            self.session, [row], self.account, record.counted_fields
        )
        self.values = values[row.id]
        self.page_fields |= {
            "title": row.get_title(self.clock.zone),
            "description": await cells.get_title_line(row, self.values, self.clock),
            "parents": await self.list_parent_links(row),
            "tab_counts": await self._get_tab_counts(),
            # The line under the title can name a listed row, and a number can count the rows
            # of another record. The page follows only its own row.
            "is_refreshed_with_dock": bool(
                self.manifest.list_listed_subjects(record) or record.counted_fields
            ),
        }
        if record.name in self.manifest.subjects:
            self.page_fields["status"] = cells.get_row_status(row)
        if source := row.title_source():
            self.shown.add(source.name)
        if record.key_field and record.title_field:
            self.shown.add(record.key_field.name)
        self.in_header |= self.shown
        pictures = await self.model.get_pictures(self.session, [row])
        if cells.is_picture(picture := pictures.get(row.id)):
            self.page_fields["image"] = ui.FileSummary.model_validate(picture)

    async def _get_tab_counts(self) -> dict[str, int]:
        counts = {}
        for field in self.lists:
            visible = self.model.get_model(field.type).select_visible_rows(self.account, self.row)
            count = select(func.count()).select_from(visible)
            counts[f"{self.model.subject_type}.{field.name}"] = count.scalar_subquery()
        if not counts:
            return {}
        totals = (await self.session.execute(select(*counts.values()))).one()
        return dict(zip(counts, totals, strict=True))

    async def _add_question(self) -> None:
        work = self.work
        if not work:
            return
        if work.gate:
            self.run = await self.session.get(Run, work.run)
        if self.asks_account:
            await self._add_own_question()
        elif work.gate:
            words = (await Question.read(self.session, self.run)).words
            title = cells.get_status_text(self.row, work)
            self.boxes.append(ui.Callout(words, title=title, tone="warning"))
        elif work.state in CARD_STATES:
            self.boxes.append(ui.GateControls(self.row))

    async def _add_own_question(self) -> None:
        attention = await self.list_rows_needing_attention()
        # This row is among them: the shell finds its own place to step to the next one.
        self.page_fields["question_links"] = [
            ui.Link(subject=row) for row, needs_answer, *_ in attention if needs_answer
        ]
        self.question_count += 1
        # The facts leave out each value that the question shows.
        self.shown.update(self._list_asked_fields(self.run.input_request or {}))
        self.boxes.append(ui.GateControls(self.row))

    def _list_asked_fields(self, ask: dict) -> list[str]:
        fields = self.record.fields_by_name
        if approves := ask.get("approves"):
            # The card holds a snapshot. A newer value on the row must still be visible.
            approval = fields[approves]
            held = {name: self.row.read_value(name) for name in approval.covers}
            current = self.record.get_covered_values(approval, held)
            covered = ask.get("covered_values", {})
            unchanged = [
                name
                for name, value in covered.items()
                if value not in EMPTY_VALUES and current.get(name) == value
            ]
            return [approves, *unchanged]
        step = self.app.workflows.get(self.work.kind).manifest.find_asked_step(ask)
        if not step:
            return []
        stored = {field.name for field in self.record.stored_fields}
        return [
            name
            for name in step.ask
            if name in stored and self.row.read_value(name) not in EMPTY_VALUES
        ]

    def _add_title_line(self) -> None:
        names = set(cells.WHOLE_VALUE.findall(self.record.title_description))
        line = self.page_fields["description"]
        is_repeated = bool(names & self.shown)
        # A long line goes only when it has fields: the facts can then show them.
        is_too_long = bool(names) and is_long(line)
        if is_repeated or is_too_long:
            self.page_fields["description"] = ""
        elif line:
            self.in_header |= names
            self.shown.update(name for name in names if self.values.get(name) not in EMPTY_VALUES)

    async def _add_site_link(self) -> None:
        url = self.record.url
        text = await render_text(url, record=self.values) if url else ""
        address = cells.get_web_address(text)
        if not address:
            return
        label = f"Open on {address.host.removeprefix('www.')}"
        # A ``url`` that is one field: the link shows the address, so the facts leave it out.
        if whole := cells.WHOLE_VALUE.fullmatch(url.strip()):
            self.shown.add(whole[1])
            self.in_header.add(whole[1])
            label = text.removeprefix("https://").removeprefix("www.")
        self.page_fields["external"] = ui.Link(label, url=text)

    async def _read_activity(self) -> None:
        row = self.row
        if self.manifest.has_activity(self.record):
            related = await row.list_related_subjects(self.account)
            identities = [
                (each.subject_app, each.subject_type, str(each.id)) for each in [row, *related]
            ]
            history = Event.select_activity(self.app.name, identities, 200)
            events = (await self.session.scalars(history)).all()
            self.line_count = len(events)
            # Newest first, so ``setdefault`` keeps the last answer to each approval.
            for event in events:
                is_own = (event.subject_type, event.subject_id) == (row.subject_type, str(row.id))
                approved = event.payload.get("approves")
                if event.type == "workflow.running" and is_own and approved:
                    self.approvals.setdefault(approved, event)
        if self.has_long_history or self.is_activity:
            # The same path as ``PageDeclarer.declare_row_pages`` declares.
            path = "activity"
            if path in [field.name for field in self.lists]:
                path = "row-activity"
            self.page_fields["activity_tab"] = f"{row.subject_type}.{path}"

    async def _add_related_work(self) -> None:
        if not any(self.page_fields["tab_counts"].values()):
            return
        listed = await self.row.list_descendants(self.account)
        items = await self._list_work_items(listed)
        if not items:
            return
        self.question_count += sum(
            bool(item.question or item.button in ("Review", "Answer")) for item in items
        )
        self.boxes.append(ui.List(items))
        # The shell shows the first three items. When all others are rows of one list, a
        # link goes to that list.
        folded = items[3:]
        folded_types = {item.link.subject.subject_type for item in folded}
        for field in self.lists:
            model = self.row.get_model(field.type)
            # A record with no page has no ``subject_type``, so ask for the page first.
            if not model.has_page() or folded_types != {model.subject_type}:
                continue
            label = f"{len(folded)} more {model.record.get_label_plural()}"
            if len(folded) == 1:
                label = f"1 more {model.record.get_label()}"
            self.page_fields["related_more"] = self._get_more_link(field, label)
            return

    def _get_more_link(self, field: spec.Field, label: str) -> ui.Link:
        if not self.has_tabs or field == self.list_field:
            return ui.Link(label, url=f"#list_{field.name}")
        page = f"{self.row.subject_type}.{field.name}"
        return ui.Link(label, page=page, arguments=self.arguments)

    async def _list_work_items(self, rows: Sequence[RecordRow]) -> list[schemas.WorkItem]:
        identities = {row: (row.subject_app, row.subject_type, str(row.id)) for row in rows}
        statuses = await self.app.get_statuses_for_subjects(
            self.session, list(identities.values()), self.account
        )
        asked = []
        waiting = []
        stopped = []
        for row, identity in identities.items():
            status = statuses[identity]
            if status.gate and status.waiting_for:
                waiting.append((row, status))
            elif status.gate:
                asked.append((row, status))
            elif status.state in STOPPED_STATES:
                stopped.append((row, status))
        requests = await self.get_requests([status.run for _, status in [*asked, *waiting]])
        titles = await self.get_row_titles([row for row, _ in [*asked, *waiting, *stopped]])
        is_short = len(asked) <= constants.SHORT_QUESTIONS
        items = [
            requests[status.run].get_item(titles[row], is_short=is_short) for row, status in asked
        ]
        for row, status in waiting:
            item = self._get_work_item(row, status, titles[row], "warning")
            item.detail = requests[status.run].words
            items.append(item)
        for row, status in stopped:
            item = self._get_work_item(row, status, titles[row], "danger")
            item.detail = get_first_paragraph(status.failure)
            item.button = "Open"
            if status.can_retry:
                item.retry = status.run
            items.append(item)
        return items

    def _get_work_item(
        self, row: RecordRow, status: SubjectStatus, title: schemas.RowTitle, tone: str
    ) -> schemas.WorkItem:
        return schemas.WorkItem(
            title.text,
            link=title.link,
            image=title.image,
            meta=status.label,
            state=ui.StatusValue(cells.get_status_text(row, status), tone=tone),
        )

    def _is_work_of(self, workflow: spec.AppWorkflow) -> bool:
        return bool(self.work) and self.work.kind == f"{self.app.name}.{workflow.name}"

    async def _read_starts(self) -> StartForms:
        # The card of a question or of a failure offers the next step of its workflow, so
        # that workflow gets no start here.
        has_card = self.asks_account or self.can_retry
        workflows = [
            workflow
            for workflow in self.manifest.list_start_workflows(self.record)
            if not (has_card and self._is_work_of(workflow))
        ]
        starts = StartForms(self.forms, workflows, self.row)
        buttons = await starts.list_actions()
        for (workflow, entries), button in zip(starts.starts, buttons, strict=True):
            self.buttons[workflow.name] = button
            # Disabled with no reason: the page already shows that the workflow is at work.
            if self._is_work_of(workflow) and self.work.state in ACTIVE_STATES:
                self.disabled[button.operation] = ""
            elif workflow.needs:
                given = {entry.name for entry in entries}
                await self._check_needs(workflow, given, button.operation)
        for workflow in starts.for_chat:
            self.boxes.append(
                ui.Callout(
                    f"Start “{workflow.get_label()}” from Chat",
                    controls=[ui.Link("Open Chat", url="/chat")],
                )
            )
        return starts

    async def _check_needs(
        self, workflow: spec.AppWorkflow, given: set[str], operation: str
    ) -> None:
        listener = self.app.workflows.get(f"{self.app.name}.{workflow.name}")
        missing = []
        try:
            await listener.check_needs(self.session, {}, self.row, guest=None)
        except StartRefusedError as error:
            # The form can give a need that has the name of one of its values.
            missing = [need for need in error.needs if need.path.partition(".")[0] not in given]
        if not missing:
            return
        label = missing[0].get_label()
        # A start with a form stays open, and the form names the need.
        if given:
            form = self.forms.options[operation]
            form.need = f"“{workflow.get_label()}” needs {label}."
            form.edit = await cells.get_edit_link(self.session, missing[0])
        else:
            self.disabled[operation] = f"Needs {label}."

    async def _add_connections(self, starts: StartForms) -> None:
        connections = Connections(self.forms, self.record, starts)
        await connections.read()
        self.disabled |= connections.disabled
        self.links = connections.links
        notices = connections.notices
        operations = {button.operation for button in self.buttons.values()}
        is_blocked = operations and operations <= self.disabled.keys()
        # When no start can run and nothing else is there to do, Connect is the main action.
        is_stuck = is_blocked and not self.boxes and not self.lists
        if is_stuck and notices and notices[0].controls:
            notices[0].controls[0].tone = "primary"
        self.boxes.extend(notices)

    async def _read_cells(self) -> None:
        names = [field.name for field in self.record.fields if field not in self.lists]
        self.columns = await self.forms.load_columns(self.model, names, [self.row])
        self.cells = {
            name: column.get_cell(self.row, self.values) for name, column in self.columns.items()
        }
        for field in self.lists:
            self.cells[field.name] = ui.NumberValue(self.get_list_count(field))

    async def _read_metrics(self) -> list[ui.Metrics]:
        fields = self.record.fields_by_name
        entries = []
        for entry in self.record.metrics:
            field = fields[entry.field]
            is_figure = field.get_type(self.row.records).is_ordered or field in self.lists
            if is_figure and entry.field not in self.shown:
                entries.append(entry)
        if not entries:
            return []
        self.metric_names = {entry.field for entry in entries}
        descriptions = [
            await cells.get_description(entry.description, self.record, self.values, self.clock)
            for entry in entries
        ]
        figures = self.make_metrics(self.record, entries, self.cells, descriptions)
        self.edit_metrics = {
            entry.field: metric for entry, metric in zip(entries, figures.metrics, strict=True)
        }
        # A question on Overview takes the place of the numbers. They are then facts. This
        # comes after ``edit_metrics``, because the edit still shows them as numbers.
        if self.asks_account and self.is_overview:
            return []
        for entry, description in zip(entries, descriptions, strict=True):
            self.shown.add(entry.field)
            if description:
                self.shown.update(cells.WHOLE_VALUE.findall(entry.description))
        return [figures]

    async def _read_list(self, field: spec.Field) -> None:
        listed = self.row.get_model(field.type)
        record = listed.record
        count = self.get_list_count(field)
        record_view = record.get_view(self.view_kind)
        view = ListView.by_key[record_view.kind](
            self, listed, record_view, month=self.month, owner=self.row
        )
        self.add = await self.get_add_control(record, self.row)
        if count and (switch := view.find_switch()):
            self.page_fields["filters"] = [switch]
        heading = "" if self.list_field else field.get_label()
        section = await view.read(self.add, heading=heading, is_inline=self.is_overview)
        self.page_fields |= view.page_fields
        self.page_fields["is_refreshed_with_dock"] |= view.is_refreshed_with_dock
        self.has_wide_list = len(record.views) > 1 or not record_view.table
        if self.is_overview:
            section.count = count
            self.has_wide_list |= view.page_fields.get("list_layout") in ("wide", "sheet")
        elif not count:
            self._move_main_action(field, section)
        self.listing = [section]

    def _move_main_action(self, field: spec.Field, section: ui.Section) -> None:
        action = self.add or self._take_button_that_fills(field.name)
        if not action:
            return
        # The empty state of the section holds ``add`` already, but no start.
        if not self.add:
            section.blocks[0].controls.append(action)
        self.has_main_action = True
        # The header does not repeat what the empty tab offers.
        self.add = None
        if self.question_count != 1 and not self.can_retry:
            action.tone = "primary"

    def _take_button_that_fills(self, name: str) -> ui.Action | None:
        for workflow in self._list_offered_workflows():
            if name in [output.name for step in workflow.steps for output in step.outputs]:
                return self.buttons.pop(workflow.name)

    def _list_offered_workflows(self) -> list[spec.AppWorkflow]:
        workflows = self.manifest.list_start_workflows(self.record)
        return [workflow for workflow in workflows if workflow.name in self.buttons]

    def _list_controls(self) -> list[ui.Link | ui.Action | ui.Menu]:
        buttons = list(self.buttons.values())
        primary = None
        if not self.has_main_action:
            primary = self._find_main_control(buttons)
        return get_header_controls(buttons, edit=self.edit, add=self.add, primary=primary)

    def _find_main_control(self, buttons: Sequence[ui.Action]) -> ui.Link | ui.Action | None:
        # The shell draws the button of an only question, or of a retry, as the main one.
        if self.question_count == 1 or self.can_retry:
            return
        if self.add:
            return self.add
        # Work in progress or stopped comes before a new start, but not before an add.
        if self.work and self.work.state in CARD_STATES:
            return
        return next((button for button in buttons if button.operation not in self.disabled), None)


class ActivityTab(RowPage):
    is_activity = True


class ListTab(RowPage):
    def __init__(
        self,
        session: AsyncSession,
        app: type[App],
        account: Account | None,
        record: spec.Record,
        row_id: int,
        field: spec.Field,
        **address,
    ) -> None:
        super().__init__(session, app, account, record, row_id, **address)
        self.list_field = field


class EditAside:
    """The values beside the form of the edit, which nobody edits there."""

    def __init__(self) -> None:
        self.facts: list[ui.Fact] = []
        self.texts: list[ui.Section] = []
        self.files: list[ui.Block] = []
        self.missing: list[str] = []

    def list_blocks(self, metrics: Sequence[ui.Metric]) -> list[ui.Block]:
        blocks = []
        if metrics:
            blocks.append(ui.Metrics(list(metrics)))
        if self.facts:
            blocks.append(ui.Facts(self.facts))
        blocks.extend([*self.texts, *self.files])
        if self.missing:
            blocks.append(ui.Facts([], missing=self.missing))
        return blocks


class RowOverview(RowPage):
    """Overview of the row. The page holds the edit of the row too, so a value can go on the
    page, beside the form of the edit, or both."""

    def __init__(self, *parts, **address) -> None:
        super().__init__(*parts, **address)
        self.main: list[ui.Block] = []
        self.facts: list[ui.Fact] = []
        self.files: list[ui.Block] = []
        self.missing: list[str] = []
        self.aside = EditAside()
        self.last_picture: ui.Section | None = None

    @property
    def has_wide_question(self) -> bool:
        if not self.asks_account:
            return False
        ask = self.run.input_request or {}
        context = ask.get("context", [])
        return bool(ask.get("preview")) or any(block["block"] == "table" for block in context)

    async def list_blocks(self, metrics: list[ui.Metrics]) -> list[ui.Block]:
        # Only a record that a workflow works on has a remove.
        removes = [await self._get_remove_action()] if self.work else []
        # Before the fields: they leave out what a drawing shows.
        self._add_drawings()
        list_facts = []
        for field in self.record.fields:
            if field in self.lists:
                list_facts.append(self._add_list(field))
            elif not self._hides(field):
                await self._add_field(field)
        # After the fields: the edit shows the boxes that they add and the numbers that they
        # leave in ``edit_metrics``.
        if self.edits:
            await self._add_edit_form(list_facts)
        # After the edit, which does not show this box.
        self._add_first_step()
        # After the first step, which can take the Edit link.
        details = self._list_details()
        history = await self._list_history()
        return [*self._lay_out(metrics, details, history), *removes]

    def _hides(self, field: spec.Field) -> bool:
        # A hidden field shows where the file names it, as ``metrics`` does.
        return field.is_hidden and field.name not in self.metric_names

    async def _get_remove_action(self) -> ui.Action:
        record = self.record
        warnings = []
        lists = [
            (self.row.records[field.type], count)
            for field in self.lists
            if (count := self.get_list_count(field))
        ]
        if lists:
            counts = " and ".join(listed.get_count(count) for listed, count in lists)
            verb = "is" if sum(count for _, count in lists) == 1 else "are"
            warnings.append(f"Its {counts} {verb} removed too.")
        labels = await self._list_active_workflows()
        if labels:
            verb = "stops" if len(labels) == 1 else "stop"
            warnings.append(f"{' and '.join(labels)} {verb}.")
        warnings.append("You cannot undo this.")
        operation = record.get_operation("remove")
        title = self.page_fields["title"]
        self.forms.options[operation] = schemas.FormOptions(kind="remove", title=f"Remove {title}?")
        destination = ui.Link(url=f"/{self.app.name}")
        if parents := self.page_fields["parents"]:
            destination = parents[-1]
        return ui.Action(
            label=record.action_label("Remove"),
            operation=operation,
            arguments=self.arguments,
            tone="danger",
            confirm="\n".join(warnings),
            link=destination,
        )

    async def _list_active_workflows(self) -> list[str]:
        row = self.row
        workflows = [
            workflow for workflow in self.app.workflows.all() if workflow.subject is self.model
        ]
        if not workflows:
            return []
        runs = Run.get_open_subjects(
            await Catalog.current(self.session),
            workflows=workflows,
            states=ACTIVE_STATES,
            account=self.account,
        ).subquery()
        kinds = await self.session.scalars(
            select(runs.c.kind)
            .where(runs.c.subject_type == row.subject_type, runs.c.subject_id == str(row.id))
            .order_by(runs.c.created_at.desc(), runs.c.run_id.desc())
        )
        return [f"“{self.app.workflows.get(kind).get_label()}”" for kind in kinds]

    def _add_drawings(self) -> None:
        for field in self.record.fields:
            held = self.row.read_value(field.name) if field.preview else None
            if not held or field.is_hidden or field.name in self.shown:
                continue
            drawings = self.page_fields.setdefault("drawings", [])
            # The shell draws drawing ``n`` in the place of the section ``drawing_n``.
            self.main.append(ui.Section(name=f"drawing_{len(drawings)}", blocks=[]))
            drawings.append(self._get_drawing(field, held))
            self.shown.add(field.name)

    def _get_drawing(self, field: spec.Field, held: str | list[str]) -> dict:
        parts = {}
        values = {}
        for part, candidates in field.preview.items():
            name = next((name for name in candidates if self.row.read_value(name)), None)
            if not name:
                continue
            parts[part] = name
            values[name] = self.row.read_value(name)
            if part in ("file", "cover"):
                values[name] = ui.FileSummary.model_validate(values[name])
            # Not the drawn file: Details still lists it.
            if part != "file":
                self.shown.add(name)
        names = self.columns[field.name].account_names
        accounts = [
            {
                "service": field.type,
                "account": names.get(account, "Account removed"),
                "fields": parts,
            }
            for account in field.list_items(held)
        ]
        fields = self.record.fields_by_name
        has_markdown = (
            "text" in parts and fields[parts["text"]].get_type(self.row.records).is_document
        )
        return {
            "label": field.get_label(),
            "accounts": accounts,
            "values": values,
            "markdown": has_markdown,
        }

    def _add_list(self, field: spec.Field) -> ui.Fact:
        """The fact that names the list beside the form of the edit."""
        metric = self.edit_metrics.pop(field.name, None)
        count = self.row.records[field.type].get_count(self.get_list_count(field))
        page = f"{self.row.subject_type}.{field.name}"
        cell = ui.TextValue(count, link=ui.Link(page=page, arguments=self.arguments))
        if metric:
            cell.description = metric.description
        # The only list stands where the file has its field. A wide one goes below the rest.
        if field == self.selected_list and not self.has_wide_list:
            self.main.extend(self.listing)
        return ui.Fact(field.get_label(), cell)

    def _counts_own_list(self, field: spec.Field) -> bool:
        if not field.is_counted or field.count_key != "count":
            return False
        return field.path in [each.name for each in self.lists]

    async def _add_field(self, field: spec.Field) -> None:
        name = field.name
        # The list shows its number itself.
        if self._counts_own_list(field):
            return
        cell = await self._get_cell(field)
        is_read = name not in self.shown
        edited = {entry.name for entry in self.edits}
        is_aside = bool(edited) and name not in edited | self.in_header | self.edit_metrics.keys()
        if not is_read and not is_aside:
            return
        label = field.get_label()
        if not cell.to_text().strip():
            if is_read:
                self.missing.append(label)
            if is_aside:
                self.aside.missing.append(label)
        elif field.is_status:
            # The head shows the status.
            return
        elif field.holds_one("file"):
            self._add_file(field, is_read=is_read, is_aside=is_aside)
        elif texts := self._list_long_texts(field):
            field_type = field.get_type(self.row.records)
            section = ui.Section(title=label, blocks=[field_type.get_block(text) for text in texts])
            if is_read:
                self.main.append(section)
            if is_aside:
                self.aside.texts.append(section)
        else:
            fact = ui.Fact(label, cell)
            if is_read:
                self.facts.append(fact)
            if is_aside:
                self.aside.facts.append(fact)

    async def _get_cell(self, field: spec.Field) -> ui.Value:
        cell = self.cells[field.name]
        if field.links_to_row(self.row.records):
            return await self._get_linked_cell(self.columns[field.name].get_linked_row(self.row))
        if field.is_counted and not cell.to_text():
            return ui.TextValue("None yet")
        event = self.approvals.get(field.name)
        # The row keeps an approval whose values changed since, and the cell shows none.
        if event and cell.to_text() == self.columns[field.name].field_type.empty_text:
            self._add_answer(field, cell, event)
        return cell

    async def _get_linked_cell(self, linked: RecordRow | None) -> ui.TextValue:
        if not linked:
            return ui.TextValue("")
        line = ""
        record = linked.record
        if linked.has_page() and record.title_description:
            values = await linked.get_row_values(
                self.session, [linked], self.account, record.counted_fields
            )
            line = await cells.get_description(
                record.title_description, record, values[linked.id], self.clock
            )
        return ui.TextValue(
            linked.get_title(self.clock.zone), link=cells.get_title_link(linked), description=line
        )

    def _add_answer(self, field: spec.Field, cell: ui.TextValue, event: Event) -> None:
        answer = event.payload["result"]
        person = (answer.get("answered_by") or "A person").partition("@")[0]
        when = format_time(event.created_at, self.clock.zone, inline=True)
        decision = "approved an earlier version"
        if answer.get("action") == "stop":
            decision = "rejected it"
        cell.description = f"{person} {decision}, {when}"
        changed = answer.get("changed_fields")
        if not changed:
            return
        controls = []
        for workflow in self._list_offered_workflows():
            if any(step.approves == field.name for step in workflow.steps):
                button = self.buttons.pop(workflow.name)
                button.label = f"{workflow.get_label()} again"
                controls.append(button)
                break
        self.boxes.append(
            ui.Callout(
                f"The approval is not valid: {', '.join(changed.values())} "
                "changed while the question was open.",
                title=f"{field.get_label()} was not recorded",
                tone="warning",
                controls=controls,
            )
        )

    def _add_file(self, field: spec.Field, *, is_read: bool, is_aside: bool) -> None:
        label = field.get_label()
        file = self.row.read_value(field.name)
        column = self.columns[field.name]
        if column.field_type.is_gone(file, column.found):
            gone = ui.Section(title=label, blocks=[ui.Text(constants.FILE_GONE)])
            if is_read:
                self.files.append(gone)
            if is_aside:
                self.aside.files.append(gone)
            return
        block = ui.Files(title=label, files=[file])
        is_media = cells.is_picture(file) or file.content_type == "video/mp4"
        picture = None
        if is_media:
            preview = field.get_type(self.row.records).get_block(file)
            picture = ui.Section(title=label, blocks=[preview, ui.Files(files=[file])])
        if is_aside:
            self.aside.files.append(picture or block)
        if not is_read:
            return
        drawings = self.page_fields.get("drawings", [])
        is_drawn = any(field.name in drawing["values"] for drawing in drawings)
        # The head shows the picture of the row and a drawing shows its file, so neither
        # is content again. Each goes to Details.
        if picture and not field.is_image and not is_drawn:
            self._add_picture(picture)
        else:
            self.files.append(block)

    def _add_picture(self, picture: ui.Section) -> None:
        if self.last_picture and self.main[-1] is self.last_picture:
            self.main[-1] = ui.Columns([self.last_picture, picture])
            self.last_picture = None
        else:
            self.main.append(picture)
            self.last_picture = picture

    def _list_long_texts(self, field: spec.Field) -> list[str]:
        field_type = field.get_type(self.row.records)
        # A field with only ``choices`` gives no type, and it holds text.
        if not field_type.is_prose and field.type:
            return []
        texts = [text for text in field.list_items(self.row.read_value(field.name)) if text]
        if field_type.is_document or any(is_long(text) for text in texts):
            return texts
        return []

    async def _add_edit_form(self, list_facts: list[ui.Fact]) -> None:
        record = self.record
        inputs = await self.forms.list_row_fields(self.edits, self.columns, self.row)
        operation = record.get_operation("edit")
        options = schemas.FormOptions(kind="edit", inputs=self.forms.get_input_options(self.edits))
        self.forms.options[operation] = options
        for entry, control in zip(self.edits, inputs, strict=True):
            column = self.columns[entry.name]
            if column.field_type.is_gone(self.row.read_value(entry.name), column.found):
                options.inputs[entry.name].gone = True
            if metric := self.edit_metrics.pop(entry.name, None):
                control.help_text = f"{control.help_text} {metric.description}".strip()
        # The lists come after the other facts.
        self.aside.facts.extend(list_facts)
        title_field = record.title_field
        is_untitled = title_field and not self.row.read_value(title_field.name)
        if not record.naming_field or is_untitled:
            self.page_fields["edit_title"] = record.get_label()
        self.page_fields["edit_aside"] = self.aside.list_blocks(list(self.edit_metrics.values()))
        self.page_fields["edit_boxes"] = await self._list_edit_boxes()
        save = ui.Action(label="Save changes", operation=operation, arguments=self.arguments)
        if self.question_count != 1:
            save.tone = "primary"
        self.page_fields["edit_form"] = ui.Form(layout="inplace", fields=inputs, action=save)

    async def _list_edit_boxes(self) -> list[ui.Block]:
        if not self.asks_account:
            # A copy: ``_add_first_step`` adds its box later, and the edit does not show it.
            return self.boxes.copy()
        # ``_add_question`` added its card first. Above the edit, the question is one line
        # in place of that card.
        title = schemas.RowTitle(
            self.page_fields["title"],
            link=ui.Link(subject=self.row),
            image=self.page_fields.get("image"),
        )
        is_short = self.question_count <= constants.SHORT_QUESTIONS
        question = await Question.read(self.session, self.run)
        item = question.get_item(title, is_short=is_short)
        return [ui.List([item]), *self.boxes[1:]]

    @property
    def _has_values(self) -> bool:
        """Whether the row holds more than its name and its state."""
        for field in self.record.fields:
            if field in self.lists or self._hides(field):
                continue
            if field.is_counted:
                if self.values.get(field.name) and not self._counts_own_list(field):
                    return True
                continue
            names_row = field.key or field.title or field.is_status
            if names_row or field.type in ("approval", "boolean"):
                continue
            if self.row.read_value(field.name) not in EMPTY_VALUES:
                return True
        return False

    def _list_empty_edits(self) -> list[str]:
        return [
            entry.label for entry in self.edits if self.row.read_value(entry.name) in EMPTY_VALUES
        ]

    def _add_first_step(self) -> None:
        has_content = self._has_values or any(self.page_fields["tab_counts"].values())
        if has_content or self.boxes or self.add:
            return
        label = self.record.get_label()
        empty = self._list_empty_edits()
        if self.edit and len(empty) >= 3:
            control = self.edit
            # The box holds the Edit link, so the header drops it.
            self.edit = None
            text = f"Start with the {empty[0]}, then add what else you know."
            title = f"This {label} is not filled in yet"
        elif self.edits:
            return
        else:
            control = self._take_writer()
            if not control:
                return
            text = f"“{control.label}” fills it in."
            title = f"This {label} has nothing in it yet"
        control.tone = "primary"
        self.has_main_action = True
        self.boxes.append(ui.Callout(text, title=title, controls=[control]))

    def _take_writer(self) -> ui.Action | None:
        fields = self.record.fields_by_name
        writers = [
            workflow.name
            for workflow in self._list_offered_workflows()
            if self.buttons[workflow.name].operation not in self.disabled
            and any(output.name in fields for step in workflow.steps for output in step.outputs)
        ]
        if len(writers) == 1:
            return self.buttons.pop(writers[0])

    def _list_details(self) -> list[ui.Section]:
        blocks = []
        if self.facts or self.missing:
            fill = None
            if self.edit and set(self.missing) & set(self._list_empty_edits()):
                label = "Fill it in" if len(self.missing) == 1 else "Fill them in"
                fill = self.edit.model_copy(update={"label": label, "tone": "default"})
            blocks.append(ui.Facts(self.facts, missing=self.missing, fill=fill))
        blocks.extend([*self.files, *self.links])
        if not blocks:
            return []
        return [ui.Section(name="details", title="Details", blocks=blocks)]

    async def _list_history(self) -> list[ui.Section]:
        is_finished = bool(self.work) and self.work.state == RunState.FINISHED
        if is_finished:
            cost = await AgentCall.get_cost_for_run(self.session, self.work.run)
            self.page_fields["cost"] = cost
        if not self.line_count and not is_finished:
            return []
        controls = []
        if self.has_long_history:
            page = self.page_fields["activity_tab"]
            controls.append(ui.Link("Show all", page=page, arguments=self.arguments))
        lines = [ui.SubjectActivity(self.row)] if self.line_count else []
        return [ui.Section(name="history", title="Activity", controls=controls, blocks=lines)]

    def _lay_out(
        self, metrics: list[ui.Metrics], details: list[ui.Section], history: list[ui.Section]
    ) -> list[ui.Block]:
        top = [*self.boxes, *metrics]
        above = []
        # ``above`` takes the whole width. ``top`` stays in the column beside Details.
        if self.has_tabs or self.has_wide_question or not self.boxes:
            above = top
            top = []
        # Two facts or files are enough to fill a side column.
        has_side = len(self.facts) + len(self.files) >= 2
        main_column = [*top, *self.main, *history]
        if has_side and main_column:
            body = [ui.Columns([ui.Stack(main_column, gap="large"), *details], layout="sidebar")]
        else:
            body = [*top, *self.main, *details, *history]
        if self.has_wide_list:
            body.extend(self.listing)
        return [*above, *body]
