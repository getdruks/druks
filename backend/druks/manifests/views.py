"""The views of the rows of a record: a table, a calendar, a chart or a timeline."""

import re
from calendar import monthrange
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from functools import cached_property
from typing import ClassVar

from sqlalchemy import Numeric, Row, Subquery, Text, and_, case, cast, func, select
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement

from druks import models, ui
from druks.core.utils.numbers import format_number
from druks.core.utils.time import format_time
from druks.durable.enums import STOPPED_STATES, RunState
from druks.durable.models import Run
from druks.durable.schemas import SubjectStatus
from druks.ui import constants as ui_constants

from . import cells, constants, schemas, spec
from .app_page import AppPage
from .models import RecordRow
from .questions import Question


def get_view_status(row: RecordRow, status: SubjectStatus | None) -> ui.StatusValue | None:
    """The state of ``row`` on a calendar or a timeline, which say nothing of finished work."""
    if status and status.state and status.state != RunState.FINISHED:
        _, tone = constants.RECENT_STATES[status.state]
        return ui.StatusValue(cells.get_status_text(row, status), tone=tone)


class ListView:
    """The rows of ``model`` in ``view``, one of the views of its record or the table of an
    app view, as the account of ``page`` sees them. On the page of ``owner`` it shows only
    the rows that ``owner`` lists. ``month`` is the month of a calendar.

    ``read`` fills ``total``, the number of the rows, and ``page_fields``, what the shell
    needs to draw the view, by the field of ``schemas.ListPage``."""

    label: ClassVar[str]
    # Whether the shell reads the page again with the dock. The stream of the rows tells it
    # only that a table changed.
    is_refreshed_with_dock = True

    def __init__(
        self,
        page: AppPage,
        model: type[RecordRow],
        view: spec.RecordView,
        *,
        month: date | None = None,
        owner: RecordRow | None = None,
    ) -> None:
        self.page = page
        self.model = model
        self.record = model.record
        self.view = view
        self.month = month
        self.owner = owner
        self.total = 0
        self.page_fields: dict = {}

    @property
    def follows(self) -> type[RecordRow] | None:
        """The rows whose stream the shell follows: those that a workflow works on."""
        if self.record.name in self.page.manifest.subjects:
            return self.model

    def find_switch(self) -> ui.RadioField | None:
        """The switch between the views of the record, on this one, when it has more than
        one."""
        views = self.record.views
        if len(views) < 2:
            return
        # The first view opens with no value in the address.
        values = {view.kind: view.kind for view in views} | {views[0].kind: ""}
        options = [ui.Option(VIEWS[kind].label, value=value) for kind, value in values.items()]
        return ui.RadioField(
            name="view", label="View", options=options, value=values[self.view.kind]
        )

    async def read(
        self, add: ui.Link | ui.Action | None, *, heading: str = "", is_inline: bool = False
    ) -> ui.Section:
        """The rows under ``heading``. A view with no row offers ``add``, unless it is
        ``is_inline``, a part of Overview of ``owner``."""
        visible = self.model.get_visible_rows(self.page.account, self.owner)
        count = select(func.count()).select_from(visible)
        self.total = await self.page.session.scalar(count)
        self.page_fields = {
            "list_total": self.total,
            "list_plural": self.record.get_label_plural(),
        }
        if self.total:
            blocks = await self.list_blocks()
        elif is_inline:
            blocks = [ui.Text(f"No {self.record.get_label_plural()} yet.")]
        else:
            blocks = [self.get_empty_state(add)]
        name = models.snake_name(self.record.name)
        if self.owner:
            name = f"list_{self.owner.record.find_list_of(self.record).name}"
        return ui.Section(name=name, title=heading, follows=self.follows, blocks=blocks)

    def get_empty_state(self, add: ui.Link | ui.Action | None) -> ui.EmptyState:
        """What a view with no row shows: where its rows come from."""
        record = self.record
        plural = record.get_label_plural()
        place = "here" if self.view.table else f"on the {self.view.kind}"
        parents = [each for each in self.model.records.values() if each.find_list_of(record)]
        creator = self._find_creator(parents[0]) if parents else None
        controls = []
        if add:
            description = f"Add the first {record.get_label()} to see it {place}."
            controls.append(add)
        elif creator:
            description = f"{plural} appear {place} when “{creator.get_label()}” is done."
        elif parents and not self.owner:
            parent = parents[0]
            description = f"{plural} are added from the page of their {parent.get_label()}."
            if parent.name in self.page.manifest.navigation_record_names:
                link = self.page.get_list_link(parent)
                controls.append(ui.Link(f"Go to {parent.get_label_plural()}", page=link.page))
        else:
            description = "You cannot add one on this page."
        if self.view.table:
            for view in record.views:
                if timed := view.calendar or view.timeline:
                    label = record.fields_by_name[timed.time.partition(".")[0]].get_label()
                    description += f" Once “{label}” is set, it also shows on the {view.kind}."
        return ui.EmptyState(f"No {plural} yet", description=description, controls=controls)

    def _find_creator(self, parent: spec.Record) -> spec.AppWorkflow | None:
        """The workflow that fills the list of ``parent`` that holds the rows."""
        name = parent.find_list_of(self.record).name
        for workflow in self.page.manifest.workflows:
            outputs = [output.name for step in workflow.steps for output in step.outputs]
            if workflow.record == parent.name and name in outputs:
                return workflow

    async def list_blocks(self) -> list[ui.Block]:
        """The questions for the caller on the rows, and then the view."""
        questions = []
        if not self.owner and self.follows:
            questions = await self._list_questions()
        return [*questions, await self.get_block()]

    async def _list_questions(self) -> list[ui.List]:
        page = self.page
        work = page.select_attention([self.model.subject_type])
        statement = (
            select(self.model, work.c.run_id)
            .join(work, work.c.subject_id == cast(self.model.id, Text))
            .where(work.c.needs_answer, self.model.is_visible_to(page.account))
            .order_by(work.c.input_requested_at, work.c.run_id)
        )
        waiting = (await page.session.execute(statement)).all()
        if not waiting:
            return []
        self.page_fields["question_count"] = len(waiting)
        runs = await page.get_requests([run_id for _, run_id in waiting])
        titles = await page.get_row_titles([row for row, _ in waiting])
        is_short = len(waiting) <= constants.SHORT_QUESTIONS
        items = [
            Question(runs[run_id]).get_item(titles[row], is_short=is_short)
            for row, run_id in waiting
        ]
        return [ui.List(items)]

    async def get_block(self) -> ui.Block:
        raise NotImplementedError

    def select_work(self) -> Subquery:
        """The work on the rows, which gives a list its order."""
        # A record with no page is no subject, so its class has no ``subject_type``.
        return self.page.select_attention([models.snake_name(self.record.name)])

    def list_columns(self, rows: Sequence[RecordRow]) -> list[str]:
        """The columns for ``rows`` by name. The title always leads. Rows with no page show the
        fields that only such a page has. A hidden field has a column only when ``columns``
        names it."""
        record = self.record
        first = self._get_first_column(rows)
        names = [first]
        if record.columns:
            status = record.status_field.name if record.status_field else None
            for column in record.columns:
                names.append("status" if column.field == status else column.field)
        if not record.columns or self.owner and not self.model.has_page():
            names.extend(
                field.name
                for field in record.fields
                if not field.is_status
                and not field.is_image
                and not field.is_hidden
                and (field.type != "markdown" or not self.model.has_page())
            )
            if record.status_field:
                names.append("status")
        if record.key_field and not record.title_field and first != record.key_field.name:
            names.append(record.key_field.name)
        if image_field := record.image_field:
            files = [row.read_value(image_field.name) for row in rows]
            if any(file and not cells.is_picture(file) for file in files):
                names.append(image_field.name)
        omitted = self._get_omitted_columns(rows) - {first}
        return [name for name in dict.fromkeys(names) if name not in omitted]

    def _get_first_column(self, rows: Sequence[RecordRow]) -> str:
        """The column that names the rows. A key such as "INV-20" says little, so a time of the
        row takes its place."""
        record = self.record
        if not record.naming_field:
            sources = [row.title_source() for row in rows]
            names = {source.name for source in sources if source}
            if len(names) == 1 and all(sources):
                return names.pop()
            return "key"
        # A record with a title can have no key to read.
        if not record.title_field and all(
            re.fullmatch(r"(?=\S*\d)\S+", row.key_text()) for row in rows
        ):
            for field in record.stored_fields:
                if field.holds_one("time") and not field.is_hidden:
                    return field.name
        return record.naming_field.name

    def _get_omitted_columns(self, rows: Sequence[RecordRow]) -> set[str]:
        """The columns that would repeat what the title, the head of each group or the page of
        ``owner`` says."""
        record = self.record
        omitted = set()
        if record.title_field and record.key_field:
            omitted.add(record.key_field.name)
        if not record.status_field:
            omitted.add("status")
        if self.owner:
            links = [
                field.name for field in record.fields if field.holds_one(self.owner.record.name)
            ]
            omitted.update(
                name for name in links if all(row.read_value(name) == self.owner.id for row in rows)
            )
        elif self.view.table:
            group = record.fields_by_name.get(self.view.table.group)
            if group and group.type != "time":
                omitted.add(group.name)
        return omitted

    def get_column(
        self, name: str, *, has_chips: bool = False
    ) -> cells.StatusColumn | cells.FieldColumn | cells.PathColumn:
        """What writes the cells of the column ``name``."""
        if name == "status":
            return cells.StatusColumn()
        if "." in name:
            listed_field, field = self.record.find_listed_field(name, self.model.records)
            return cells.PathColumn(self.model, listed_field, field, self.page.clock)
        field = self.record.fields_by_name[name]
        return cells.FieldColumn(self.model, field, self.page.clock, has_chips=has_chips)

    def add_missing(
        self, rows: Sequence[RecordRow], total: int, label: str = "", *, is_undated: bool = False
    ) -> None:
        """Say how many rows the view leaves out because they have no value for ``label``, or
        no value at all. ``rows`` are the first of them."""
        if not total:
            return
        subject = f"“{label}” is not set" if label else "No value is set"
        message = f"{subject} on {self.record.get_count(total)}:"
        if is_undated and total == self.total:
            message = f"{subject} on any {self.record.get_label()} yet."
        zone = self.page.clock.zone
        missing = schemas.MissingValues(
            message=message,
            rows=[
                ui.TextValue(row.get_title(zone), link=cells.get_title_link(row)) for row in rows
            ],
            total=total,
        )
        self.page_fields.setdefault("missing_values", []).append(missing)


class TableView(ListView):
    """At most 100 rows, or in a tab each row that ``owner`` lists, in the columns that
    ``list_columns`` gives. An entry of ``columns`` can give a column its label and the small
    line under its value. The rows with a question for the caller come first, then those whose
    work failed, unless the view has groups. A short question stands above the table, with its
    answer.

    The view gives each row its group: the value of a field with choices, the day of a time in
    the timezone of the account, the cell of the row that a link names, or the state of the
    row. Under its day, a time shows the hour only."""

    label = "List"

    # What the rows show, each by the id of the row.
    statuses: dict[int, SubjectStatus]
    values: dict[int, dict]
    titles: dict[int, schemas.RowTitle]
    related: dict[int, list[ui.StatusValue]]
    # The rows with a question for the caller, the runs that ask, and the questions that stand
    # above the table.
    waiting: dict[int, SubjectStatus]
    requests: dict[str, Run]
    short: dict[int, schemas.WorkItem]
    # How many rows wait on each other question.
    heads: Counter
    # What writes the cells, and the small line under each, by the name of the column.
    columns: dict[str, cells.StatusColumn | cells.FieldColumn | cells.PathColumn]
    descriptions: dict[str, str]
    # The word that each row shows for its state, in the order of the groups.
    words: dict[int, str]
    # The line that tells two linked rows with the same title apart, by their ids.
    linked_lines: dict[int, str]

    @cached_property
    def group_field(self) -> spec.Field | None:
        if not self.owner:
            return self.record.fields_by_name.get(self.view.table.group)

    @property
    def groups_by_status(self) -> bool:
        return self.view.table.group == "status" and not self.owner

    async def list_blocks(self) -> list[ui.Block]:
        page = self.page
        rows = await self._read_rows()
        names = self.list_columns(rows)
        # A row can name a row that it lists, and it can show a number over the rows of
        # another record. The table follows only its own rows.
        self.is_refreshed_with_dock = bool(
            page.manifest.list_listed_subjects(self.record)
            or self.record.counted_fields
            or self.total > len(rows)
        )
        self.descriptions = {
            entry.field: entry.description
            for entry in self.record.columns
            if entry.description and entry.field in names
        }
        counted = [
            field
            for field in self.record.counted_fields
            if self.descriptions or field.name in names
        ]
        self.statuses = await page.get_statuses(self.model, rows)
        self.values = await self.model.get_row_values(page.session, rows, page.account, counted)
        self.titles = await page.get_title_cells(self.model, rows, self.values)
        self.related = {}
        if not self.owner:
            self.related = await page.get_listed_row_facts(self.model, rows)
        await self._read_questions(rows)
        await self._load_columns(names, rows)
        rows = self._sort_rows(rows)
        table_rows = [await self._get_table_row(row, names) for row in rows]
        if self.view.table.group and not self.owner and len(rows) == self.total:
            counts = Counter(str(entry.group) for entry in table_rows)
            for row, entry in zip(rows, table_rows, strict=True):
                note = self.record.get_count(counts[str(entry.group)])
                self.titles[row.id].group_note = note
        self._add_layout(names)
        table = ui.Table(columns=self._list_table_columns(names), rows=table_rows)
        if not self.short:
            return [table]
        questions = ui.Section(
            name="short_questions",
            title="Needs you",
            count=len(self.short),
            blocks=[ui.List(list(self.short.values()))],
        )
        return [questions, table]

    async def _read_rows(self) -> list[RecordRow]:
        page = self.page
        table = self.view.table
        is_capped = not self.owner and self.total > models.BOARD_LIMIT
        related = None
        if is_capped and not table.group and page.manifest.list_listed_subjects(self.record):
            related = select(page.select_listed_work(self.model).subquery().c.owner_id)
        statement = self.model.select_list_rows(
            page.account, self.select_work(), table, self.owner, capped=is_capped, related=related
        )
        if is_capped:
            statement = statement.limit(models.BOARD_LIMIT)
        return list(await page.session.scalars(statement))

    async def _read_questions(self, rows: Sequence[RecordRow]) -> None:
        self.waiting = {
            row_id: status
            for row_id, status in self.statuses.items()
            if status.gate and not status.waiting_for
        }
        self.short = {}
        self.requests = {}
        if self.waiting and not self.owner:
            self.page_fields["question_count"] = len(self.waiting)
            runs = [status.run for status in self.waiting.values()]
            self.requests = await self.page.get_requests(runs)
            if len(self.waiting) <= constants.SHORT_QUESTIONS:
                for row in rows:
                    if row.id in self.waiting:
                        question = Question(self.requests[self.waiting[row.id].run])
                        if question.fits_line:
                            item = question.get_item(self.titles[row.id], is_short=True)
                            self.short[row.id] = item
        self.heads = Counter(
            (status.kind, status.is_approval)
            for row_id, status in self.waiting.items()
            if row_id not in self.short
        )

    async def _load_columns(self, names: Sequence[str], rows: Sequence[RecordRow]) -> None:
        page = self.page
        # The title cell names the row, so the first column loads nothing.
        written = list(names[1:])
        if self.group_field:
            written.append(self.group_field.name)
        self.columns = {name: self.get_column(name, has_chips=True) for name in written}
        for column in self.columns.values():
            await column.load(page.session, rows, page.account)
        self.linked_lines = {}
        if self.group_field and self.group_field.links_to_row(self.model.records):
            linked = self.columns[self.group_field.name].found.values()
            titles = Counter(row.get_title(page.clock.zone) for row in linked)
            alike = [row for row in linked if titles[row.get_title(page.clock.zone)] > 1]
            if alike:
                row_cells = await page.get_title_cells(type(alike[0]), alike)
                self.linked_lines = {row_id: cell.description for row_id, cell in row_cells.items()}

    def _sort_rows(self, rows: list[RecordRow]) -> list[RecordRow]:
        """The query gave ``rows`` in the order of the list. A question, a failure and the work
        on a listed row come before the other rows, and a group by state keeps its rows
        together."""
        self.words = {}
        if not self.view.table.group or self.owner:
            rows = sorted(rows, key=self._get_place)
        if self.groups_by_status:
            self.words = self._get_status_words(rows)
            rows_by_id = {row.id: row for row in rows}
            rows = [rows_by_id[row_id] for row_id in self.words]
        return rows

    def _get_place(self, row: RecordRow) -> tuple[int, int]:
        status = self.statuses.get(row.id)
        if row.id in self.waiting and row.id not in self.short:
            if self.owner:
                return 0, 0
            return 0, list(self.heads).index((status.kind, status.is_approval))
        if status and status.state in STOPPED_STATES:
            return 1, 0
        return (2 if self.related.get(row.id) else 3), 0

    def _get_status_words(self, rows: Sequence[RecordRow]) -> dict[int, str]:
        """The word that each row shows for its state, in the order of the groups of
        ``group: status``: "Needs you", "Failed", the word for work in progress, then the
        words of the ``status`` field in the order of its choices, then its other words in
        their order, and the rows with no word last. A row whose work finished has the word of
        its ``status`` field alone. The rows of one group keep their order."""
        words = {}
        for row in rows:
            status = self.statuses.get(row.id)
            words[row.id] = cells.get_status_text(row, status)
            # Finished work is no group. Its row stands with the rows of no status value.
            # ast-grep-ignore: rule-2 -- Only an approval has an answer, and False is "Rejected".
            if status and status.state == RunState.FINISHED and status.approved is None:
                words[row.id] = cells.get_row_status(row).default
        heads = [
            ui_constants.NEEDS_YOU,
            ui_constants.NEEDS_APPROVAL,
            *sorted({word for word in words.values() if word.startswith("Waiting for ")}),
            ui_constants.FAILED,
            ui_constants.WORKING,
            ui_constants.STOPPED,
        ]
        if field := self.record.status_field:
            heads.extend(spec.choice_label(choice) for choice in field.choices)
        order = {}
        for row_id, word in words.items():
            if word in heads:
                order[row_id] = (heads.index(word), "")
            else:
                order[row_id] = (len(heads) + (not word), word)
        return {row_id: words[row_id] for row_id in sorted(words, key=order.get)}

    async def _get_table_row(self, row: RecordRow, names: Sequence[str]) -> ui.TableRow:
        first = names[0]
        zone = self.page.clock.zone
        values = self.values[row.id]
        self._fill_title(row, first)
        day = None
        if self.group_field:
            day = self.columns[self.group_field.name].get_group_day(row)
        row_cells = {
            name: column.get_cell(row, values, day) for name, column in self.columns.items()
        }
        group = self._get_group(row, row_cells)
        for name in self.columns.keys() & self.descriptions.keys():
            line = await cells.get_description(
                self.descriptions[name], self.record, values, self.page.clock
            )
            if line:
                cell = row_cells[name]
                row_cells[name] = ui.TextValue(cells.get_cell_text(cell, zone), description=line)
                if cell.value == "text":
                    row_cells[name].link = cell.link
        row_cells[first] = self.titles[row.id]
        return ui.TableRow([row_cells[name] for name in names], group=group, key=str(row.id))

    def _fill_title(self, row: RecordRow, first: str) -> None:
        """Put the work on ``row`` in its title cell, with the button that the state asks
        for."""
        title = self.titles[row.id]
        naming_field = self.record.naming_field
        if naming_field and first != naming_field.name:
            when = row.read_value(first)
            title.text = format_time(when, self.page.clock.zone) if when else "Not set"
        title.related = self.related.get(row.id, [])
        status = self.statuses.get(row.id)
        if not status or not status.state or status.state == RunState.FINISHED:
            return
        if row.id in self.waiting and not self.owner:
            if row.id not in self.short:
                ask = self.requests[status.run].input_request or {}
                title.button = "Answer" if ask.get("questions") else "Review"
                if self.view.table.group:
                    title.work = status
            return
        title.work = status
        if self.owner:
            if status.state in STOPPED_STATES:
                title.work = status.model_copy(update={"failure": None})
        elif status.can_retry:
            title.button = "Try again"

    def _get_group(self, row: RecordRow, row_cells: dict[str, ui.Value]) -> str | ui.TextValue:
        """The head of the group of ``row``, and the state and the note of that head."""
        if self.owner:
            return ""
        if self.groups_by_status:
            return self._get_status_group(row)
        if self.group_field:
            return self._get_field_group(row, row_cells)
        if self.heads and not self.view.table.group:
            return self._get_question_group(row)
        return ""

    def _get_status_group(self, row: RecordRow) -> str:
        word = self.words[row.id]
        if not word:
            return f"Other {self.record.get_label_plural()}"
        status = self.statuses.get(row.id)
        tone = "neutral"
        if status and status.state:
            _, tone = constants.RECENT_STATES[status.state]
        self.titles[row.id].group_state = ui.StatusValue(word, tone=tone)
        return word

    def _get_field_group(
        self, row: RecordRow, row_cells: dict[str, ui.Value]
    ) -> str | ui.TextValue:
        field = self.group_field
        group = self.columns[field.name].get_group(row)
        if line := self.linked_lines.get(row.read_value(field.name)):
            cell = row_cells[field.name]
            cell.text = f"{cell.text} · {line}"
            group = cell if cell.link else cell.text
        return group or f"No {field.get_label()}"

    def _get_question_group(self, row: RecordRow) -> str:
        """The rows that wait on the same question stand together, and then the other rows."""
        title = self.titles[row.id]
        if title.button not in ("Review", "Answer"):
            count = len(self.titles) - self.heads.total()
            label = self.record.get_label() if count == 1 else self.record.get_label_plural()
            return f"{count} other {label}"
        status = self.statuses[row.id]
        count = self.heads[status.kind, status.is_approval]
        group = cells.get_status_text(row, status)
        verb = "waits" if count == 1 else "wait"
        rows = self.record.get_count(count)
        title.group_state = ui.StatusValue(group, tone="warning")
        title.group_note = f"{status.label} · {rows} {verb} for your answer"
        return group

    def _list_table_columns(self, names: Sequence[str]) -> list[ui.TableColumn]:
        first = names[0]
        labels = self._get_labels()
        fields = self.record.fields_by_name
        columns = []
        for name in names:
            align = "start"
            # The title cell is words, also when the key is a number.
            if name != first and name in fields and fields[name].holds_one("number"):
                align = "end"
            columns.append(ui.TableColumn(labels[name], align=align))
        return columns

    def _get_labels(self) -> dict[str, str]:
        """The label of each column by its name. An entry of ``columns`` can give it."""
        record = self.record
        labels = {"key": record.get_label(), "status": "Status"}
        status_name = None
        if record.status_field:
            status_name = record.status_field.name
            labels["status"] = record.status_field.get_label()
        labels |= {name: field.get_label() for name, field in record.fields_by_name.items()}
        for entry in record.columns:
            name = "status" if entry.field == status_name else entry.field
            listed_field, field = record.find_listed_field(entry.field, self.model.records)
            if listed_field:
                listed = self.model.records[listed_field.type]
                labels[name] = f"{listed.get_label()} {field.get_label()}"
            if entry.label:
                labels[name] = entry.label
        return labels

    def _add_layout(self, names: Sequence[str]) -> None:
        """How the shell lays out the table, and the column that gives the order."""
        group = self.view.table.group
        count = len(names) - 1 - ("status" in names)
        if count >= 6 or self.owner and not self.model.has_page():
            layout = "sheet"
        elif count >= 4:
            layout = "wide"
        elif count >= 2 or self.heads and not group and not self.owner:
            layout = "ledger"
        else:
            layout = "items"
        self.page_fields["list_layout"] = layout
        self.page_fields["list_sort"] = {
            str(names.index(name.lstrip("-"))): (
                "descending" if name.startswith("-") else "ascending"
            )
            for name in self.view.table.sort[:1]
            if name.lstrip("-") in names
        }


class CalendarView(ListView):
    """The weeks of ``month``, by default the month of today for the account, with one entry for
    each row that the account sees and each time that the view gives it. The title of an entry
    opens the page of the row when it has one."""

    label = "Calendar"

    async def get_block(self) -> ui.Calendar:
        page = self.page
        clock = page.clock
        month = self.month or clock.today
        # The block shows whole weeks from Monday, with the days around the month.
        first = month.replace(day=1)
        last = month.replace(day=monthrange(month.year, month.month)[1])
        days = [
            first - timedelta(days=first.weekday()),
            last + timedelta(days=7 - last.weekday()),
        ]
        start, end = (datetime(day.year, day.month, day.day, tzinfo=clock.zone) for day in days)
        events = self.model.select_calendar_rows(page.account, self.view.calendar, self.owner)
        moment = events.selected_columns.moment
        statement = events.where(moment >= start, moment < end)
        entries = (await page.session.execute(statement)).all()
        await self._add_undated(events.where(moment.is_(None)))

        options = self._get_options()
        if not any(first <= clock.get_day(when) <= last for _, when, _ in entries):
            options.nearest = await self._find_nearest_month(events, first)
        self.page_fields["calendar_options"] = options
        statuses = await page.get_statuses(self.model, [row for row, *_ in entries])
        return ui.Calendar(month, [self._get_item(entry, statuses) for entry in entries])

    def _get_item(self, entry: Row, statuses: dict[int, SubjectStatus]) -> schemas.RowItem:
        row, when, listed = entry
        item = schemas.RowItem(
            when=when,
            title=row.get_title(self.page.clock.zone),
            link=cells.get_title_link(row),
            status=get_view_status(row, statuses.get(row.id)),
        )
        if listed:
            item.description = listed.get_title(self.page.clock.zone)
        if self.record.status_field:
            item.choice = cells.get_row_status(row).default
        return item

    async def _add_undated(self, undated) -> None:
        session = self.page.session
        total = await session.scalar(
            select(func.count()).select_from(undated.order_by(None).subquery())
        )
        named = await session.execute(undated.limit(constants.MISSING_VALUES_ROWS))
        name = self.view.calendar.time
        _, field = self.record.find_listed_field(name, self.model.records)
        field = field or self.record.fields_by_name[name]
        self.add_missing([row for row, *_ in named], total, field.get_label())

    def _get_options(self) -> schemas.CalendarOptions:
        options = schemas.CalendarOptions()
        if status_field := self.record.status_field:
            options.label = status_field.get_label()
            # A colour tells two choices apart. It says nothing about what a choice means.
            for index, choice in enumerate(status_field.choices):
                options.choices[spec.choice_label(choice)] = [1, 3, 5, 7][index % 4]
        return options

    async def _find_nearest_month(self, events, first: date) -> date | None:
        """The month with an entry that is the nearest to ``first``, the later one of two."""
        dates = events.order_by(None).subquery()
        local = func.timezone(self.page.clock.zone.key, dates.c.moment)
        months = await self.page.session.scalars(
            select(func.date_trunc("month", local)).distinct().where(dates.c.moment.is_not(None))
        )

        def get_distance(day: date) -> tuple[int, bool]:
            return abs((day.year - first.year) * 12 + day.month - first.month), day < first

        return min((month.date() for month in months), key=get_distance, default=None)


class ChartView(ListView):
    """One point for each category that the account sees, with the numbers of its rows added up.
    An ordered axis, over a time, a number or a code such as "W12", keeps the last 100
    categories, so a chart over time keeps the newest. Each other axis keeps the first 100, and
    the rows with no category are its last one."""

    label = "Chart"

    # The visible rows with their category and numbers, as ``select_chart_rows`` gives them.
    rows: Subquery
    # One row for each category.
    groups: Subquery
    numbers: list[ColumnElement]
    # Whether each category is a code, a few letters before a number.
    has_codes: bool

    @cached_property
    def category(self) -> spec.Field:
        return self.record.fields_by_name[self.view.chart.categories]

    @property
    def is_ordered(self) -> bool:
        return self.category.type in ("time", "number") or self.has_codes

    async def get_block(self) -> ui.Chart:
        page = self.page
        chart = self.view.chart
        self.rows = self.model.select_chart_rows(
            page.account, chart, self.select_work(), self.get_table(), self.owner
        )
        self.numbers = [self.rows.c[f"n{index}"] for index in range(len(chart.series))]
        self.groups = (
            select(
                self.rows.c.key,
                func.count().label("rows"),
                func.min(self.rows.c.place).label("place"),
                func.min(self.rows.c.id).label("row"),
                # A sum of no number is no number: it is different from zero.
                *(func.sum(number).label(number.name) for number in self.numbers),
            )
            .group_by(self.rows.c.key)
            .subquery()
        )
        total, included = await self._count_categories()
        statement = self._select_points().limit(models.BOARD_LIMIT)
        points = (await page.session.execute(statement)).mappings().all()
        if self.is_ordered:
            points = points[::-1]
        await self._add_left_out()
        keys = [point["key"] for point in points]
        links = []
        common = ""
        if self.category.type == "time" and keys:
            categories, common = self._get_times(keys)
        else:
            categories, links = await self._get_categories(points)
        fields = self.record.fields_by_name
        series = [
            ui.ChartSeries(
                label=fields[name].get_label(), points=[point[number.name] for point in points]
            )
            for name, number in zip(chart.series, self.numbers, strict=True)
        ]
        notes = self._list_notes(categories, common, total, included)
        self._add_options(series, links, notes, has_points=bool(categories))
        title = ""
        if len(series) <= 3:
            names = ", ".join(one.label for one in series[:-1])
            title = f"{names} and {series[-1].label}" if names else series[-1].label
            title = f"{title} {self._get_axis_words()}"
        return ui.Chart(
            kind=chart.kind,
            title=title,
            categories=categories,
            category_label=self.category.get_label(),
            series=series,
        )

    def get_table(self) -> spec.Table:
        """The table of the record, whose order the categories keep."""
        return next((view.table for view in self.record.views if view.table), spec.Table())

    def _get_axis_words(self) -> str:
        if self.category.type == "time":
            return "over time"
        return f"by {self.category.get_label()}"

    async def _count_categories(self) -> tuple[int, int]:
        """How many categories the chart has, and how many rows they add up."""
        groups = self.groups
        named = groups.c.key.is_not(None)
        counts = [
            func.count().filter(named),
            func.coalesce(func.sum(groups.c.rows).filter(named), 0),
            func.count(),
            func.coalesce(func.sum(groups.c.rows), 0),
        ]
        if self.category.type in ("text", "slug", None) and not self.category.choices:
            start = func.regexp_replace(groups.c.key, "[0-9]+$", "")
            is_code = groups.c.key.regexp_match("[0-9]$") & (func.char_length(start) <= 5)
            counts.extend([func.bool_and(is_code), func.count(start.distinct())])
        statement = select(*counts)
        row = (await self.page.session.execute(statement)).one()
        named_total, named_rows, total, rows, *code = row
        self.has_codes = code == [True, 1]
        return (named_total, named_rows) if self.is_ordered else (total, rows)

    def _select_points(self):
        """The categories in the order in which the chart keeps them, the last one of an ordered
        axis first."""
        groups = self.groups
        category = self.category
        chart = self.view.chart
        named = groups.c.key.is_not(None)
        if self.has_codes:
            number = cast(func.substring(groups.c.key, "[0-9]+$"), Numeric)
            return select(groups).where(named).order_by(number.desc(), groups.c.place.desc())
        if self.is_ordered:
            return select(groups).where(named).order_by(groups.c.key.desc())
        sort = self.get_table().sort
        is_sorted_by_category = bool(sort) and sort[0].removeprefix("-") == category.name
        is_ranked = chart.kind == "bar" and not category.choices and not is_sorted_by_category
        order = [groups.c.place]
        if chart.kind == "pie" or is_ranked:
            order = [groups.c.n0.desc().nulls_last(), groups.c.place]
        elif category.choices:
            places = {choice: index for index, choice in enumerate(category.choices)}
            order = [case(places, value=groups.c.key), groups.c.place]
        return select(groups).order_by(named.desc(), *order)

    async def _add_left_out(self) -> None:
        """Name the rows that the plot leaves out: a row with no place on an ordered axis, a row
        with no number at all, and a row with no number for one series."""
        session = self.page.session
        fields = self.record.fields_by_name
        labels = [fields[name].get_label() for name in self.view.chart.series]
        left_out = []
        if self.is_ordered:
            left_out.append((self.category.get_label(), self.rows.c.key.is_(None)))
        no_number = and_(*(number.is_(None) for number in self.numbers))
        if len(labels) == 1:
            left_out.append((labels[0], no_number))
        else:
            left_out.append(("", no_number))
            for label, number in zip(labels, self.numbers, strict=True):
                left_out.append((label, number.is_(None) & ~no_number))
        counts = [func.count().filter(condition) for _, condition in left_out]
        totals = (await session.execute(select(*counts))).one()
        for (label, condition), total in zip(left_out, totals, strict=True):
            if total:
                first_ids = select(self.rows.c.id).where(condition).order_by(self.rows.c.place)
                first_ids = first_ids.limit(constants.MISSING_VALUES_ROWS)
                ids = list(await session.scalars(first_ids))
                rows = await session.scalars(select(self.model).where(self.model.id.in_(ids)))
                rows_by_id = {row.id: row for row in rows}
                self.add_missing([rows_by_id[row_id] for row_id in ids], total, label)

    def _get_times(self, keys: Sequence[datetime]) -> tuple[list[str], str]:
        """The words of each time on the axis, and the hour that all of them have. They leave
        out the year and the hour when these tell nothing."""
        times = [key.astimezone(self.page.clock.zone) for key in keys]
        days = Counter(time.date() for time in times)
        hours = {f"{time:%H:%M}" for time in times}
        has_same_hour = len(times) > 1 and len(hours) == 1
        common = ""
        if has_same_hour and hours != {"00:00"}:
            common = f"All at {times[0]:%H:%M}"
        day_format = "%-d %b"
        if times[0].year != times[-1].year:
            day_format = "%-d %b %Y"
        words = []
        for time in times:
            day = time.strftime(day_format)
            hour = f"{time:%H:%M}"
            if len(days) == 1 and len(times) > 1:
                words.append(hour)
            elif days[time.date()] > 1 or not has_same_hour and hour != "00:00":
                words.append(f"{day}, {hour}")
            else:
                words.append(day)
        return words, common

    async def _get_categories(self, points: Sequence) -> tuple[list[str], list[ui.Link | None]]:
        """The words of each category, and the page of each linked row."""
        page = self.page
        statement = select(self.model).where(self.model.id.in_([point["row"] for point in points]))
        rows = list(await page.session.scalars(statement))
        column = self.get_column(self.category.name)
        await column.load(page.session, rows, page.account)
        keys = [point["key"] for point in points]
        words = [column.get_category(key) or f"No {self.category.get_label()}" for key in keys]
        links = []
        if self.category.links_to_row(self.model.records):
            for key in keys:
                linked = column.found.get(key)
                links.append(cells.get_title_link(linked) if linked else None)
        return words, links

    def _list_notes(
        self, categories: Sequence[str], common: str, total: int, included: int
    ) -> list[str]:
        """What the line under the title says of the range and of what the chart added up."""
        notes = []
        if (self.category.type == "time" or self.has_codes) and len(categories) > 1:
            notes.append(f"{categories[0]} to {categories[-1]}")
        if common:
            notes.append(common)
        if included > total:
            notes.append(f"{self.record.get_count(included)} added up")
        if total > len(categories):
            # A chart in another order keeps its first points, as the list keeps its first rows.
            side = "Last" if self.is_ordered else "First"
            counted = f"{format_number(total)} categories"
            if total == included:
                counted = self.record.get_count(total)
            notes.append(f"{side} {len(categories)} of {counted}")
        return notes

    def _add_options(
        self,
        series: Sequence[ui.ChartSeries],
        links: list[ui.Link | None],
        notes: Sequence[str],
        *,
        has_points: bool,
    ) -> None:
        label = self.category.get_label()
        options = schemas.ChartOptions(
            axis="name",
            label=f"{self.record.get_label_plural()} {self._get_axis_words()}",
            range=" · ".join(notes),
            noun=label,
            empty="",
            links=links,
        )
        if self.category.type == "time":
            options.axis = "time"
            options.noun = "date"
        elif self.is_ordered:
            options.axis = "ordered"
        # ast-grep-ignore: rule-2 -- A series of zeroes still has numbers.
        if has_points and all(point is None for one in series for point in one.points):
            subject = f"“{series[0].label}” is not set" if len(series) == 1 else "No value is set"
            which = "the" if self.total == 1 else "any of the"
            options.empty = f"{subject} on {which} {self.record.get_count(self.total)}."
        self.page_fields["chart_options"] = options


class TimelineView(ListView):
    """The rows that the account sees and that have the time of the view, oldest first. Each
    entry is the title of its row in full, its small line, its state and its other fields. A
    tab shows each row that ``owner`` lists, and a list its last 100 rows."""

    label = "Timeline"

    async def get_block(self) -> ui.Timeline:
        page = self.page
        session = page.session
        visible = self.model.get_visible_rows(page.account, self.owner)
        time = self.view.timeline.time
        moment = visible.c[time]
        counts = select(func.count(moment), func.count().filter(moment.is_(None)))
        dated, left_out = (await session.execute(counts.select_from(visible))).one()
        statement = select(aliased(self.model, visible))
        undated = statement.where(moment.is_(None)).order_by(visible.c.id)
        self.add_missing(
            list(await session.scalars(undated.limit(constants.MISSING_VALUES_ROWS))),
            left_out,
            self.record.fields_by_name[time].get_label(),
            is_undated=True,
        )
        newest = statement.where(moment.is_not(None)).order_by(moment.desc(), visible.c.id.desc())
        if not self.owner:
            # A tab shows each row that its owner lists, as its table does.
            newest = newest.limit(models.BOARD_LIMIT)
        # Two rows with the same time keep the order of their ids.
        rows = list(await session.scalars(newest))[::-1]
        if dated > len(rows):
            self.page_fields["dated_total"] = dated
        return ui.Timeline(await self._list_items(rows))

    async def _list_items(self, rows: Sequence[RecordRow]) -> list[schemas.RowItem]:
        page = self.page
        record = self.record
        time = self.view.timeline.time
        omitted = {"key", "status", time, *cells.WHOLE_VALUE.findall(record.title_description)}
        if record.naming_field:
            omitted.add(record.naming_field.name)
        names = [name for name in self.list_columns(rows) if name not in omitted]
        columns = {name: self.get_column(name) for name in names}
        for column in columns.values():
            await column.load(page.session, rows, page.account)
        labels = {name: column.field.get_label() for name, column in columns.items()}
        labels |= {entry.field: entry.label for entry in record.columns if entry.label}
        values = await self.model.get_row_values(
            page.session, rows, page.account, record.counted_fields
        )
        related = await page.get_listed_row_facts(self.model, rows)
        statuses = await page.get_statuses(self.model, rows)
        items = []
        for row in rows:
            work = statuses.get(row.id)
            status = get_view_status(row, work)
            if (
                not status
                and record.status_field
                and (choice := row.read_value(record.status_field.name))
            ):
                status = ui.StatusValue(spec.choice_label(choice))
            meta = []
            for name, column in columns.items():
                if text := column.get_line(row, values[row.id]):
                    meta.append(f"{labels[name]} {text}")
            if work and work.state in STOPPED_STATES and work.failure:
                meta.append(work.failure)
            items.append(
                schemas.RowItem(
                    when=row.read_value(time),
                    title=row.get_title(page.clock.zone),
                    description=await cells.get_title_line(row, values[row.id], page.clock),
                    link=cells.get_title_link(row),
                    status=status,
                    meta=" · ".join(meta),
                    related=related.get(row.id, []),
                    stopped=bool(work and work.state in (RunState.CANCELLED, RunState.ORPHANED)),
                )
            )
        return items


# The class of each kind of view, by its key in the file, which is its name in an address.
VIEWS: dict[str, type[ListView]] = {
    "table": TableView,
    "calendar": CalendarView,
    "chart": ChartView,
    "timeline": TimelineView,
}
