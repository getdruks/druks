"""The pages that Druks makes for one row of a record of an App file."""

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

from . import actions, cells, constants, schemas, spec
from .app_page import AppPage, get_first_paragraph, get_header_controls
from .exceptions import StartRefusedError
from .forms import Connections, StartForms
from .models import RecordRow
from .questions import Question
from .views import VIEWS

# What a field with no value holds. Zero and False are values.
EMPTY_VALUES = (None, "", [])


def is_long(text: str) -> bool:
    """Whether ``text`` needs more room than a fact or the line under a title has."""
    return len(text) > 120 or len(text.splitlines()) > 4


class RowPage(AppPage):
    """A page of the row ``row_id`` of ``record``: its Overview, the tab of a list, or its
    activity. All of them have the same head, and above their own content the question or the
    failure of the row, the work on the rows that it lists, and the services to connect.

    No page shows a hidden field, unless ``metrics`` names it. ``shown`` holds the names of the
    fields that stand elsewhere on the page, so that the facts do not repeat them, and
    ``in_header`` those of the header, which the edit keeps."""

    # The list that the page shows, for the tab of a list.
    list_field: spec.Field | None = None
    is_activity = False

    row: RecordRow
    # Where the work on the row stands, when a workflow works on its record.
    work: SubjectStatus | None
    # What a template reads of the row.
    values: dict
    # What writes the cells of the row, and its cells, by the name of the field.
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
        self.edits = actions.list_edit_entries(record, self.model.records)
        # The fields of ``schemas.RecordPage`` other than its blocks and controls.
        self.page_fields: dict = {"forms": self.forms.options}
        self.shown: set[str] = set()
        self.in_header: set[str] = set()
        # What stands above the content, such as the question.
        self.boxes: list[ui.Block] = []
        # The numbers above the content, the fields that they name, and those of them that no
        # other part of the edit shows.
        self.metrics: list[ui.Metrics] = []
        self.metric_names: set[str] = set()
        self.edit_metrics: dict[str, ui.Metric] = {}
        self.question_count = 0
        # The run whose question waits, and whether that question needs the whole width.
        self.run: Run | None = None
        self.has_wide_question = False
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
    def has_tabs(self) -> bool:
        return bool(self.page_fields.get("activity_tab") or self.list_field or len(self.lists) >= 2)

    @property
    def selected_list(self) -> spec.Field | None:
        """The list on the page. Overview of a record with a single list and no other tab shows
        that list itself."""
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
        await self._read_head()
        await self._add_question()
        self._add_title_line()
        await self._add_site_link()
        await self._read_activity()
        await self._add_related_work()
        starts = await self._read_starts()
        await self._add_connections(starts)
        await self._read_cells()
        await self._add_metrics()
        if self.selected_list:
            await self._read_list(self.selected_list)
        blocks = await self.list_blocks()
        self.page_fields["question_count"] = self.question_count
        self.page_fields["disabled_starts"] = self.disabled
        return schemas.RecordPage(**self.page_fields, controls=self._list_controls(), blocks=blocks)

    async def list_blocks(self) -> list[ui.Block]:
        """The content of a tab. Overview has its own."""
        content = self.listing
        if self.is_activity:
            content = [ui.SubjectActivity(self.row)]
        return [*self.boxes, *self.metrics, *content]

    def get_missing_page(self) -> ui.Page:
        """The page of a row that is not there, or that the account does not see."""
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
        """The path, the line under the title, the picture and the number of visible rows in
        each list. When a workflow works on the record, the head shows the status of the
        row."""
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
            visible = self.model.get_model(field.type).get_visible_rows(self.account, self.row)
            count = select(func.count()).select_from(visible)
            counts[f"{self.model.subject_type}.{field.name}"] = count.scalar_subquery()
        if not counts:
            return {}
        totals = (await self.session.execute(select(*counts.values()))).one()
        return dict(zip(counts, totals, strict=True))

    async def _add_question(self) -> None:
        """The question of the row, or the work in progress or stopped."""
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
        elif work.state in (*STOPPED_STATES, RunState.SCHEDULED, RunState.RUNNING):
            self.boxes.append(ui.GateControls(self.row))

    async def _add_own_question(self) -> None:
        """The question for the account, with the links to the other rows that wait for it. The
        facts leave out each value that the question shows."""
        attention = await self.list_rows_needing_attention()
        self.page_fields["question_links"] = [
            ui.Link(subject=row) for row, needs_answer, *_ in attention if needs_answer
        ]
        self.question_count = 1
        ask = self.run.input_request or {}
        has_table = any(block["block"] == "table" for block in ask.get("context", []))
        self.has_wide_question = bool(ask.get("preview")) or has_table
        self.shown.update(self._list_asked_fields(ask))
        self.boxes.append(ui.GateControls(self.row))

    def _list_asked_fields(self, ask: dict) -> list[str]:
        """The fields of the row whose value the question ``ask`` shows."""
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
        """Leave out the line under the title when it says what the question says, or when it
        is too long for the header. The facts then show its fields."""
        names = set(cells.WHOLE_VALUE.findall(self.record.title_description))
        line = self.page_fields["description"]
        if names & self.shown or names and is_long(line):
            self.page_fields["description"] = ""
        elif line:
            self.in_header |= names
            self.shown.update(name for name in names if self.values.get(name) not in EMPTY_VALUES)

    async def _add_site_link(self) -> None:
        """The link to the ``url`` of the record, when it gives one web address."""
        url = self.record.url
        text = await render_text(url, record=self.values) if url else ""
        address = cells.get_web_address(text)
        if not address:
            return
        label = f"Open on {address.host.removeprefix('www.')}"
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
            for event in events:
                is_own = (event.subject_type, event.subject_id) == (row.subject_type, str(row.id))
                approved = event.payload.get("approves")
                if event.type == "workflow.running" and is_own and approved:
                    self.approvals.setdefault(approved, event)
        if self.line_count > 10 or self.is_activity:
            path = "activity"
            if path in [field.name for field in self.lists]:
                path = "row-activity"
            self.page_fields["activity_tab"] = f"{row.subject_type}.{path}"

    async def _add_related_work(self) -> None:
        """The questions and the failures on the rows that the row lists, and the rows that
        these list."""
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
        hidden = {item.link.subject.subject_type for item in items[3:]}
        for field in self.lists:
            model = self.row.get_model(field.type)
            if model.has_page() and hidden == {model.subject_type}:
                count = len(items) - 3
                label = f"{count} more {model.record.get_label_plural()}"
                if count == 1:
                    label = f"1 more {model.record.get_label()}"
                self.page_fields["related_more"] = self._get_more_link(field, label)
                return

    def _get_more_link(self, field: spec.Field, label: str) -> ui.Link:
        """The link to the list ``field``, which can be on this page."""
        if not self.has_tabs or field == self.list_field:
            return ui.Link(label, url=f"#list_{field.name}")
        page = f"{self.row.subject_type}.{field.name}"
        return ui.Link(label, page=page, arguments=self.arguments)

    async def _list_work_items(self, rows: Sequence[RecordRow]) -> list[schemas.WorkItem]:
        """The questions for the account on ``rows``, then the questions for someone else, then
        the work that stopped."""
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
        """The starts of the row, without the workflow whose question or failure the page
        shows, because its card offers the next step."""
        has_card = self.asks_account or self.work and self.work.can_retry
        workflows = [
            workflow
            for workflow in self.manifest.list_start_workflows(self.record)
            if not (has_card and self._is_work_of(workflow))
        ]
        starts = StartForms(self.forms, workflows, self.row)
        buttons = await starts.list_actions()
        for (workflow, entries), button in zip(starts.starts, buttons, strict=True):
            self.buttons[workflow.name] = button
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
        """Say what ``workflow`` misses. Its form can give the values ``given``. A form stays
        open to the person and names the need, and a start with no form is disabled."""
        listener = self.app.workflows.get(f"{self.app.name}.{workflow.name}")
        try:
            await listener.check_needs(self.session, {}, self.row, guest=None)
        except StartRefusedError as error:
            missing = [need for need in error.needs if need.path.partition(".")[0] not in given]
        else:
            return
        if not missing:
            return
        label = missing[0].get_label()
        if given:
            form = self.forms.options[operation]
            form.need = f"“{workflow.get_label()}” needs {label}."
            form.edit = await missing[0].get_edit_link(self.session)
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
        if notices and notices[0].controls and is_blocked and not self.boxes and not self.lists:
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

    async def _add_metrics(self) -> None:
        """The ``metrics`` that hold a number or a time stand above the content, unless the page
        asks the account a question there. Then they are facts, as each other one is."""
        fields = self.record.fields_by_name
        entries = []
        for entry in self.record.metrics:
            field = fields[entry.field]
            is_number = field.type in ("number", "time", "duration") or field in self.lists
            if is_number and entry.field not in self.shown:
                entries.append(entry)
        if not entries:
            return
        self.metric_names = {entry.field for entry in entries}
        descriptions = [
            await cells.get_description(entry.description, self.record, self.values, self.clock)
            for entry in entries
        ]
        figures = self.make_metrics(self.record, entries, self.cells, descriptions)
        self.edit_metrics = {
            entry.field: metric for entry, metric in zip(entries, figures.metrics, strict=True)
        }
        if self.asks_account and self.is_overview:
            return
        self.metrics.append(figures)
        for entry, description in zip(entries, descriptions, strict=True):
            self.shown.add(entry.field)
            if description:
                self.shown.update(cells.WHOLE_VALUE.findall(entry.description))

    async def _read_list(self, field: spec.Field) -> None:
        """The rows that the row lists in ``field``, with the views of the listed record."""
        listed = self.row.get_model(field.type)
        record = listed.record
        count = self.get_list_count(field)
        shown = record.get_view(self.view_kind)
        view = VIEWS[shown.kind](self, listed, shown, month=self.month, owner=self.row)
        self.add = await self.get_add_control(record, self.row)
        if count and (switch := view.find_switch()):
            self.page_fields["filters"] = [switch]
        heading = "" if self.list_field else field.get_label()
        section = await view.read(self.add, heading=heading, is_inline=self.is_overview)
        self.page_fields |= view.page_fields
        self.page_fields["is_refreshed_with_dock"] |= view.is_refreshed_with_dock
        self.has_wide_list = len(record.views) > 1 or not shown.table
        if self.is_overview:
            section.count = count
            self.has_wide_list |= view.page_fields.get("list_layout") in ("wide", "sheet")
        elif not count:
            self._move_main_action(field, section)
        self.listing = [section]

    def _move_main_action(self, field: spec.Field, section: ui.Section) -> None:
        """An empty tab offers its add, or else the start that fills the list, in its own
        place. The header does not repeat it."""
        action = self.add
        if not action:
            action = self._take_button_that_fills(field.name)
            if action:
                section.blocks[0].controls.append(action)
        if action:
            self.has_main_action = True
            self.add = None
            if self.question_count != 1 and not (self.work and self.work.can_retry):
                action.tone = "primary"

    def _take_button_that_fills(self, name: str) -> ui.Action | None:
        """The button of the first workflow with the output ``name``. It leaves the header."""
        for workflow in self._list_offered_workflows():
            if name in [output.name for step in workflow.steps for output in step.outputs]:
                return self.buttons.pop(workflow.name)

    def _list_offered_workflows(self) -> list[spec.AppWorkflow]:
        """The workflows whose button is in the header."""
        workflows = self.manifest.list_start_workflows(self.record)
        return [workflow for workflow in workflows if workflow.name in self.buttons]

    def _list_controls(self) -> list[ui.Link | ui.Action | ui.Menu]:
        buttons = list(self.buttons.values())
        primary = None
        if not self.has_main_action:
            primary = self._find_main_control(buttons)
        return get_header_controls(buttons, edit=self.edit, add=self.add, primary=primary)

    def _find_main_control(self, buttons: Sequence[ui.Action]) -> ui.Link | ui.Action | None:
        """A question, a failure and the work in progress come before a new start."""
        work = self.work
        if self.question_count == 1 or work and work.can_retry:
            return
        if self.add:
            return self.add
        if work and work.state in (*STOPPED_STATES, RunState.SCHEDULED, RunState.RUNNING):
            return
        return next((button for button in buttons if button.operation not in self.disabled), None)


class ActivityTab(RowPage):
    """The activity of the row."""

    is_activity = True


class ListTab(RowPage):
    """The rows that the row lists in ``field``, with the views of the listed record, which
    ``view`` and ``month`` choose as on its list."""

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
    """What stands beside the form of the edit: the values of the row that nobody edits."""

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
    """Overview of the row. The question, the failure and the services to connect come first.
    Long texts, pictures and drawings are the content, and each other value is a fact in
    Details. The list of a record with a single list stands among them.

    The page holds its edit too: the form with each value that a person can change, and beside
    it the other values."""

    def __init__(self, *parts, **address) -> None:
        super().__init__(*parts, **address)
        self.main: list[ui.Block] = []
        self.facts: list[ui.Fact] = []
        self.files: list[ui.Block] = []
        self.missing: list[str] = []
        # The edit names each list after its other facts.
        self.list_facts: list[ui.Fact] = []
        self.aside = EditAside()
        # The fields that a drawing shows.
        self.drawn: set[str] = set()
        self.last_picture: ui.Section | None = None

    async def list_blocks(self) -> list[ui.Block]:
        removes = [await self._get_remove_action()] if self.work else []
        self._add_drawings()
        for field in self.record.fields:
            if field in self.lists:
                self._add_list(field)
            elif not field.is_hidden or field.name in self.metric_names:
                await self._add_field(field)
        if self.edits:
            await self._add_edit_form()
        self._add_first_step()
        details = self._list_details()
        history = await self._list_history()
        return [*self._lay_out(details, history), *removes]

    async def _get_remove_action(self) -> ui.Action:
        """The remove says what Druks removes and stops with the row."""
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
        operation = actions.get_record_operation("remove", record)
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
        """The label of each workflow that works on the row now."""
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
        """A drawing of the row for each account that a field with ``preview`` holds."""
        for field in self.record.fields:
            held = self.row.read_value(field.name) if field.preview else None
            if not held or field.is_hidden or field.name in self.shown:
                continue
            drawings = self.page_fields.setdefault("drawings", [])
            self.main.append(ui.Section(name=f"drawing_{len(drawings)}", blocks=[]))
            drawings.append(self._get_drawing(field, held))
            self.drawn.add(field.name)

    def _get_drawing(self, field: spec.Field, held: str | list[str]) -> dict:
        """What the shell draws: the accounts ``held``, and the first field with a value for
        each part of the drawing."""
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
            if part != "file":
                self.drawn.add(name)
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
        has_markdown = "text" in parts and fields[parts["text"]].type == "markdown"
        return {
            "label": field.get_label(),
            "accounts": accounts,
            "values": values,
            "markdown": has_markdown,
        }

    def _add_list(self, field: spec.Field) -> None:
        """The edit names each list with its number. The read page shows the only list in its
        place, unless it needs the whole width."""
        metric = self.edit_metrics.pop(field.name, None)
        count = self.row.records[field.type].get_count(self.get_list_count(field))
        page = f"{self.row.subject_type}.{field.name}"
        cell = ui.TextValue(count, link=ui.Link(page=page, arguments=self.arguments))
        if metric:
            cell.description = metric.description
        self.list_facts.append(ui.Fact(field.get_label(), cell))
        if field == self.selected_list and not self.has_wide_list:
            self.main.extend(self.listing)

    def _counts_own_list(self, field: spec.Field) -> bool:
        """Whether ``field`` is the number of rows of a list, which the list shows itself."""
        if not field.is_counted or field.count_key != "count":
            return False
        return field.path in [each.name for each in self.lists]

    async def _add_field(self, field: spec.Field) -> None:
        """Put the value of ``field`` on the page, and beside the edit when nobody edits it
        there."""
        name = field.name
        if self._counts_own_list(field):
            return
        cell = await self._get_cell(field)
        is_read = name not in self.shown | self.drawn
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
            return
        elif field.type == "file":
            self._add_file(field, is_read=is_read, is_aside=is_aside)
        elif texts := self._list_long_texts(field):
            block = ui.Markdown if field.type == "markdown" else ui.Text
            section = ui.Section(title=label, blocks=[block(text) for text in texts])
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
        """The title of ``linked``, and under the title of a row with a page the small line of
        that row."""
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
        """Say under ``cell``, an approval that the row does not have, who answered last. When
        a value changed while the question was open, offer the start that asks again."""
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
            if not controls and any(step.approves == field.name for step in workflow.steps):
                button = self.buttons.pop(workflow.name)
                button.label = f"{workflow.get_label()} again"
                controls.append(button)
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
        """A picture or a video is content, unless a drawing shows it or it is the picture of
        the row. Each other file is in Details."""
        label = field.get_label()
        file = self.row.read_value(field.name)
        if file.id in self.columns[field.name].found:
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
        if picture and not field.is_image and not is_drawn:
            self._add_picture(picture)
        else:
            self.files.append(block)

    def _add_picture(self, picture: ui.Section) -> None:
        """Two pictures that follow each other stand side by side."""
        if self.last_picture and self.main[-1] is self.last_picture:
            self.main[-1] = ui.Columns([self.last_picture, picture])
            self.last_picture = None
        else:
            self.main.append(picture)
            self.last_picture = picture

    def _list_long_texts(self, field: spec.Field) -> list[str]:
        """The texts of ``field`` when they need more room than a fact has."""
        if field.type not in ("markdown", "text", None):
            return []
        texts = [text for text in field.list_items(self.row.read_value(field.name)) if text]
        if field.type == "markdown" or any(is_long(text) for text in texts):
            return texts
        return []

    async def _add_edit_form(self) -> None:
        """The edit uses the stored values, wherever the page shows each field."""
        record = self.record
        inputs = await self.forms.list_row_fields(self.edits, self.columns, self.row)
        operation = actions.get_record_operation("edit", record)
        options = schemas.FormOptions(kind="edit", inputs=self.forms.get_input_options(self.edits))
        self.forms.options[operation] = options
        for entry, control in zip(self.edits, inputs, strict=True):
            # An editable list of rows has no column here.
            column = self.columns.get(entry.name)
            if column and column.field_type.is_gone(self.row.read_value(entry.name), column.found):
                options.inputs[entry.name].gone = True
            if metric := self.edit_metrics.pop(entry.name, None):
                control.help_text = f"{control.help_text} {metric.description}".strip()
        self.aside.facts.extend(self.list_facts)
        has_title = record.naming_field and (
            not record.title_field or self.row.read_value(record.title_field.name)
        )
        if not has_title:
            self.page_fields["edit_title"] = record.get_label()
        self.page_fields["edit_aside"] = self.aside.list_blocks(list(self.edit_metrics.values()))
        self.page_fields["edit_boxes"] = await self._list_edit_boxes()
        save = ui.Action(label="Save changes", operation=operation, arguments=self.arguments)
        if self.question_count != 1:
            save.tone = "primary"
        self.page_fields["edit_form"] = ui.Form(layout="inplace", fields=inputs, action=save)

    async def _list_edit_boxes(self) -> list[ui.Block]:
        """The boxes above the edit. The question is one line there."""
        if not self.asks_account:
            return self.boxes.copy()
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
            if field in self.lists or field.is_hidden and field.name not in self.metric_names:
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
        """The label of each value that a person can give and the row does not have."""
        return [
            entry.label for entry in self.edits if self.row.read_value(entry.name) in EMPTY_VALUES
        ]

    def _add_first_step(self) -> None:
        """A row that holds nothing yet says how it gets its values: from the edit, or from the
        one workflow that writes them."""
        has_rows = any(self.page_fields["tab_counts"].values())
        if self._has_values or has_rows or self.boxes or self.add:
            return
        label = self.record.get_label()
        empty = self._list_empty_edits()
        if self.edit and len(empty) >= 3:
            control = self.edit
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
        """The button of the only workflow that can start now and writes a field of the row."""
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
        if self.line_count > 10:
            page = self.page_fields["activity_tab"]
            controls.append(ui.Link("Show all", page=page, arguments=self.arguments))
        lines = [ui.SubjectActivity(self.row)] if self.line_count else []
        return [ui.Section(name="history", title="Activity", controls=controls, blocks=lines)]

    def _lay_out(self, details: list[ui.Section], history: list[ui.Section]) -> list[ui.Block]:
        """Details stand at the side when they have enough to fill it."""
        top = [*self.boxes, *self.metrics]
        above = []
        if self.has_tabs or self.has_wide_question or not self.boxes:
            above = top
            top = []
        has_side = len(self.facts) + len(self.files) >= 2
        if has_side and (self.main or top or history):
            content = ui.Stack([*top, *self.main, *history], gap="large")
            body = [ui.Columns([content, *details], layout="sidebar")]
        else:
            body = [*top, *self.main, *details, *history]
        if self.has_wide_list:
            body.extend(self.listing)
        return [*above, *body]
