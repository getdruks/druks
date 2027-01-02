from calendar import monthrange
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from functools import cached_property
from typing import ClassVar

import sqlalchemy
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement

from druks import models, ui
from druks.accounts.models import Account
from druks.core.utils.numbers import format_number
from druks.core.utils.time import format_time
from druks.durable.enums import STOPPED_STATES, RunState
from druks.durable.schemas import SubjectStatus
from druks.registry import ChosenByKey
from druks.ui import constants as ui_constants

from . import cells, constants, schemas, spec
from .app_page import AppPage
from .models import RecordRow
from .questions import Question


def get_view_status(row: RecordRow, status: SubjectStatus | None) -> ui.StatusValue | None:
    if status and status.state and status.state != RunState.FINISHED:
        _, tone = constants.RECENT_STATES[status.state]
        return ui.StatusValue(cells.get_status_text(row, status), tone=tone)


def _get_choice_position(field: spec.Field, value: ColumnElement) -> ColumnElement:
    positions = {choice: index for index, choice in enumerate(field.choices)}
    return sqlalchemy.case(positions, value=value)


class ListView(ChosenByKey):
    """``read`` fills ``total`` and ``page_fields``, which holds values for the fields of
    ``schemas.ListPage``. With ``owner``, the view has only the rows that ``owner`` lists."""

    label: ClassVar[str]
    # No stream reports a change to a calendar, a chart or a timeline, so the shell reads
    # such a page again with the dock.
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
        if self.record.name in self.page.manifest.subjects:
            return self.model

    @property
    def is_only_place_for_fields(self) -> bool:
        return bool(self.owner) and not self.model.has_page()

    def find_switch(self) -> ui.RadioField | None:
        views = self.record.views
        if len(views) < 2:
            return
        # The first view opens with no value in the address.
        values = {view.kind: view.kind for view in views} | {views[0].kind: ""}
        options = [
            ui.Option(self.by_key[kind].label, value=value) for kind, value in values.items()
        ]
        return ui.RadioField(
            name="view", label="View", options=options, value=values[self.view.kind]
        )

    async def read(
        self, add: ui.Link | ui.Action | None, *, heading: str = "", is_inline: bool = False
    ) -> ui.Section:
        visible = self.model.select_visible_rows(self.page.account, self.owner)
        count = sqlalchemy.select(sqlalchemy.func.count()).select_from(visible)
        self.total = await self.page.session.scalar(count)
        self.page_fields = {
            "list_total": self.total,
            "list_plural": self.record.get_label_plural(),
        }
        if self.total:
            blocks = await self.list_blocks()
        elif is_inline:
            # Overview of a row keeps the add in its header, so its empty list is one line.
            blocks = [ui.Text(f"No {self.record.get_label_plural()} yet.")]
        else:
            blocks = [self.get_empty_state(add)]
        name = models.snake_name(self.record.name)
        if self.owner:
            name = f"list_{self.owner.record.find_list_of(self.record).name}"
        return ui.Section(name=name, title=heading, follows=self.follows, blocks=blocks)

    def get_empty_state(self, add: ui.Link | ui.Action | None) -> ui.EmptyState:
        record = self.record
        plural = record.get_label_plural()
        place = "here" if self.view.table else f"on the {self.view.kind}"
        owners = (each for each in self.model.records.values() if each.find_list_of(record))
        parent = next(owners, None)
        creator = self._find_creator(parent) if parent else None
        controls = []
        if add:
            description = f"Add the first {record.get_label()} to see it {place}."
            controls.append(add)
        elif creator:
            description = f"{plural} appear {place} when “{creator.get_label()}” is done."
        elif parent and not self.owner:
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
        name = parent.find_list_of(self.record).name
        for workflow in self.page.manifest.workflows:
            outputs = [output.name for step in workflow.steps for output in step.outputs]
            if workflow.record == parent.name and name in outputs:
                return workflow

    async def list_blocks(self) -> list[ui.Block]:
        questions = []
        # The page of the owner already has the questions of the rows that it lists.
        if not self.owner and self.follows:
            questions = await self._list_questions()
        return [*questions, await self.get_block()]

    async def _list_questions(self) -> list[ui.List]:
        page = self.page
        work = await page.select_attention([self.model.subject_type])
        statement = (
            sqlalchemy.select(self.model, work.c.run_id)
            .join(work, work.c.subject_id == sqlalchemy.cast(self.model.id, sqlalchemy.Text))
            .where(work.c.needs_answer, self.model.is_visible_to(page.account))
            .order_by(work.c.input_requested_at, work.c.run_id)
        )
        waiting = (await page.session.execute(statement)).all()
        if not waiting:
            return []
        self.page_fields["question_count"] = len(waiting)
        requests = await page.get_requests([run_id for _, run_id in waiting])
        titles = await page.get_row_titles([row for row, _ in waiting])
        is_short = len(waiting) <= constants.SHORT_QUESTIONS
        items = [
            requests[run_id].get_item(titles[row], is_short=is_short) for row, run_id in waiting
        ]
        return [ui.List(items)]

    async def get_block(self) -> ui.Block:
        raise NotImplementedError

    async def get_list_order(
        self,
        rows: sqlalchemy.Subquery,
        table: spec.Table,
        *,
        capped: bool,
        related: sqlalchemy.Select | None,
    ) -> tuple[list[ColumnElement], list[tuple[sqlalchemy.FromClause, ColumnElement]]]:
        """The ``ORDER BY`` of ``rows``, and the outer joins that it needs, each as a table and
        its condition. ``capped`` says that the list cuts the rows. ``related`` selects the ids
        of the rows with work on a row that they list."""
        has_page = self.model.has_page()
        order = []
        joins = []
        if table.group and table.group != "status":
            order, joins = self._get_group_order(rows, table)
        if has_page:
            # A record with no page is no subject, and its class has no ``subject_type``.
            work = await self.page.select_attention([self.model.subject_type])
            joins.append((work, work.c.subject_id == sqlalchemy.cast(rows.c.id, sqlalchemy.Text)))
            # ``_sort_rows`` puts questions and failures first, but leaves a row with a short
            # question in its place. The query does it only for a cut, which must keep these
            # rows, and for groups, which ``_sort_rows`` does not reorder.
            is_grouped = table.group and not self.owner
            if capped or is_grouped:
                priority = sqlalchemy.case(
                    (work.c.needs_answer, 0), (work.c.run_id.is_not(None), 1), else_=2
                )
                order.append(priority)
        # ast-grep-ignore: rule-2 -- SQL expressions have no truth value.
        if related is not None:
            # The cut must keep the rows with work on a row that they list.
            order.append(rows.c.id.in_(related).desc())
        order.extend(self._get_sort_order(rows, table.sort))
        if has_page:
            asked_at = sqlalchemy.case((work.c.needs_answer, work.c.input_requested_at))
            order.append(asked_at.nulls_last())
            if not table.sort:
                order.extend([rows.c.updated_at.desc(), rows.c.id.desc()])
        # The id makes the order total, so each read cuts the same rows.
        return [*order, rows.c.id], joins

    def _get_group_order(
        self, rows: sqlalchemy.Subquery, table: spec.Table
    ) -> tuple[list[ColumnElement], list[tuple[sqlalchemy.FromClause, ColumnElement]]]:
        account = self.page.account
        group = self.record.fields_by_name[table.group]
        column = rows.c[group.name]
        if group.links_to_row(self.model.records):
            linked = self.model.get_model(group.type)
            linked_rows = linked.select_visible_rows(account)
            title = sqlalchemy.cast(linked_rows.c[linked.record.key_field.name], sqlalchemy.Text)
            if title_field := linked.record.title_field:
                title = sqlalchemy.func.coalesce(
                    sqlalchemy.func.nullif(linked_rows.c[title_field.name], ""), title
                )
            # Two linked rows can have one title. The id keeps the rows of each together.
            order = [title.nulls_last(), linked_rows.c.id.nulls_last()]
            return order, [(linked_rows, linked_rows.c.id == column)]
        if group.choices:
            return [_get_choice_position(group, column).nulls_last()], []
        timezone = Account.get_local_timezone(account)
        local_day = sqlalchemy.func.date(sqlalchemy.func.timezone(timezone, column))
        is_sorted_newest_first = table.sort[:1] == [f"-{group.name}"]
        if is_sorted_newest_first:
            local_day = local_day.desc()
        return [local_day.nulls_last()], []

    def _get_sort_order(
        self, rows: sqlalchemy.Subquery, sort: Sequence[str]
    ) -> list[ColumnElement]:
        order = []
        for name in sort:
            field = self.record.fields_by_name[name.removeprefix("-")]
            value = self.model.get_field_value(field, rows, self.page.account)
            if field.choices:
                value = _get_choice_position(field, value)
            if name.startswith("-"):
                value = value.desc()
            order.append(value.nulls_last())
        return order

    def list_columns(self, rows: Sequence[RecordRow]) -> list[str]:
        """The names of the columns for ``rows``. The first one is the title."""
        record = self.record
        first = self._get_first_column(rows)
        names = [first]
        names.extend(self._get_column_name(column.field) for column in record.columns)
        if not record.columns or self.is_only_place_for_fields:
            has_page = self.model.has_page()
            for field in record.fields:
                if field.is_status or field.is_image or field.is_hidden:
                    continue
                # A document is too long for a cell, and the page of its row shows it.
                if has_page and field.get_type(self.model.records).is_document:
                    continue
                names.append(field.name)
            if record.status_field:
                names.append("status")
        if record.key_field and not record.title_field and first != record.key_field.name:
            names.append(record.key_field.name)
        # The title cell shows only a picture, so any other file needs a column.
        if image_field := record.image_field:
            files = [row.read_value(image_field.name) for row in rows]
            if any(file and not cells.is_picture(file) for file in files):
                names.append(image_field.name)
        omitted = self._get_omitted_columns(rows) - {first}
        return [name for name in dict.fromkeys(names) if name not in omitted]

    def _get_column_name(self, field_name: str) -> str:
        status_field = self.record.status_field
        if status_field and status_field.name == field_name:
            # This column shows the state of the work, and the value only when there is none.
            return "status"
        return field_name

    def _get_first_column(self, rows: Sequence[RecordRow]) -> str:
        record = self.record
        if record.title_field:
            return record.title_field.name
        if not record.key_field:
            sources = [row.title_source() for row in rows]
            names = {source.name for source in sources if source}
            if len(names) == 1 and all(sources):
                return names.pop()
            # No field has this name. The column takes the label of the record.
            return "key"
        keys = [row.key_text() for row in rows]
        are_codes = all(key.split() == [key] and any(map(str.isdecimal, key)) for key in keys)
        # A key such as "INV-20" says little, so a time of the row leads in its place.
        if are_codes:
            for field in record.stored_fields:
                if field.holds_one("time") and not field.is_hidden:
                    return field.name
        return record.key_field.name

    def _get_omitted_columns(self, rows: Sequence[RecordRow]) -> set[str]:
        """The columns that would only repeat the title, the head of a group or the page of
        ``owner``."""
        record = self.record
        omitted = set()
        if record.title_field and record.key_field:
            omitted.add(record.key_field.name)
        if not record.status_field:
            omitted.add("status")
        if self.owner:
            for field in record.fields:
                links_owner = field.holds_one(self.owner.record.name)
                if links_owner and all(row.read_value(field.name) == self.owner.id for row in rows):
                    omitted.add(field.name)
        elif self.view.table:
            group = record.fields_by_name.get(self.view.table.group)
            # The head of a group of times gives only the day, so the column keeps the hour.
            if group and not group.holds_one("time"):
                omitted.add(group.name)
        return omitted

    def get_column(
        self, name: str, *, has_chips: bool = False
    ) -> cells.StatusColumn | cells.FieldColumn | cells.PathColumn:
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
        """Tell the page that the view leaves out ``total`` rows with no ``label``, or with no
        value at all. ``rows`` are the first of them."""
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


class TableView(ListView, key="table"):
    label = "List"

    # What the rows show, each by the id of the row.
    statuses: dict[int, SubjectStatus]
    values: dict[int, dict]
    titles: dict[int, schemas.RowTitle]
    related: dict[int, list[ui.StatusValue]]
    # The rows with a question for the caller, the runs that ask, and the questions that stand
    # above the table.
    waiting: dict[int, SubjectStatus]
    requests: dict[str, Question]
    short: dict[int, schemas.WorkItem]
    # How many rows wait on each question that is not short, by the kind of the run and
    # whether it asks an approval.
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

    @property
    def groups_by_question(self) -> bool:
        return bool(self.heads) and not self.view.table.group and not self.owner

    async def list_blocks(self) -> list[ui.Block]:
        page = self.page
        rows = await self._read_rows()
        names = self.list_columns(rows)
        # The stream of the rows misses a change of a listed row, of a number that counts the
        # rows of another record, and of a row past the limit of a long list.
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
        # A cut list would give a group a wrong count.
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
        # As in ``_sort_rows``, only a table with no group puts the work on listed rows first.
        if is_capped and not table.group and page.manifest.list_listed_subjects(self.record):
            listed_work = await page.select_listed_work(self.model)
            related = sqlalchemy.select(listed_work.subquery().c.owner_id)
        statement = await self.select_list_rows(capped=is_capped, related=related)
        if is_capped:
            statement = statement.limit(models.BOARD_LIMIT)
        return list(await page.session.scalars(statement))

    async def select_list_rows(
        self, *, capped: bool, related: sqlalchemy.Select | None
    ) -> sqlalchemy.Select:
        rows = self.model.select_visible_rows(self.page.account, self.owner)
        order, joins = await self.get_list_order(
            rows, self.view.table, capped=capped, related=related
        )
        statement = sqlalchemy.select(aliased(self.model, rows)).order_by(*order)
        for target, condition in joins:
            statement = statement.outerjoin(target, condition)
        return statement

    async def _read_questions(self, rows: Sequence[RecordRow]) -> None:
        # A gate with ``waiting_for`` asks someone else.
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
                self._add_short_questions(rows)
        self.heads = Counter(
            (status.kind, status.is_approval)
            for row_id, status in self.waiting.items()
            if row_id not in self.short
        )

    def _add_short_questions(self, rows: Sequence[RecordRow]) -> None:
        for row in rows:
            if status := self.waiting.get(row.id):
                question = self.requests[status.run]
                if question.fits_line:
                    self.short[row.id] = question.get_item(self.titles[row.id], is_short=True)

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
        if not self.group_field or not self.group_field.links_to_row(self.model.records):
            return
        linked = self.columns[self.group_field.name].found.values()
        zone = page.clock.zone
        title_counts = Counter(row.get_title(zone) for row in linked)
        alike = [row for row in linked if title_counts[row.get_title(zone)] > 1]
        if alike:
            row_cells = await page.get_title_cells(type(alike[0]), alike)
            self.linked_lines = {row_id: cell.description for row_id, cell in row_cells.items()}

    def _sort_rows(self, rows: list[RecordRow]) -> list[RecordRow]:
        self.words = {}
        if not self.view.table.group or self.owner:
            # The sort is stable, so the rows of one place keep the order of the query.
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
            question_place = list(self.heads).index((status.kind, status.is_approval))
            return 0, question_place
        if status and status.state in STOPPED_STATES:
            return 1, 0
        return (2 if self.related.get(row.id) else 3), 0

    def _get_status_words(self, rows: Sequence[RecordRow]) -> dict[int, str]:
        """The word of each row for its state, by row id. The order of the result is the order of
        the groups of ``group: status``, and the rows of one group keep their order."""
        words = {}
        for row in rows:
            status = self.statuses.get(row.id)
            words[row.id] = cells.get_status_text(row, status)
            # "Finished" is no group. Such a row takes the word of its status value, if any.
            # ast-grep-ignore: rule-2 -- Only an approval has an answer, and False is "Rejected".
            if status and status.state == RunState.FINISHED and status.approved is None:
                words[row.id] = cells.get_row_status(row).default
        known_words = [
            ui_constants.NEEDS_YOU,
            ui_constants.NEEDS_APPROVAL,
            *sorted({word for word in words.values() if word.startswith("Waiting for ")}),
            ui_constants.FAILED,
            ui_constants.WORKING,
            ui_constants.STOPPED,
        ]
        if field := self.record.status_field:
            known_words.extend(spec.choice_label(choice) for choice in field.choices)
        places = {}
        for row_id, word in words.items():
            if word in known_words:
                places[row_id] = (known_words.index(word), "")
            else:
                places[row_id] = (len(known_words) + (not word), word)
        return {row_id: words[row_id] for row_id in sorted(words, key=places.get)}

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
            if not line:
                continue
            cell = row_cells[name]
            row_cells[name] = ui.TextValue(cells.get_cell_text(cell, zone), description=line)
            if cell.value == "text":
                row_cells[name].link = cell.link
        row_cells[first] = self.titles[row.id]
        return ui.TableRow([row_cells[name] for name in names], group=group, key=str(row.id))

    def _fill_title(self, row: RecordRow, first: str) -> None:
        title = self.titles[row.id]
        naming_field = self.record.naming_field
        is_led_by_time = naming_field and first != naming_field.name
        if is_led_by_time:
            when = row.read_value(first)
            title.text = format_time(when, self.page.clock.zone) if when else "Not set"
        title.related = self.related.get(row.id, [])
        status = self.statuses.get(row.id)
        if not status or not status.state or status.state == RunState.FINISHED:
            return
        if row.id in self.waiting and not self.owner:
            if row.id not in self.short:
                ask = self.requests[status.run].ask
                title.button = "Answer" if ask.get("questions") else "Review"
                # With no group, the head above the row already names the question.
                if self.view.table.group:
                    title.work = status
            return
        title.work = status
        if self.owner:
            # The page of the owner already shows the failure, above the table.
            if status.state in STOPPED_STATES:
                title.work = status.model_copy(update={"failure": None})
        elif status.can_retry:
            title.button = "Try again"

    def _get_group(self, row: RecordRow, row_cells: dict[str, ui.Value]) -> str | ui.TextValue:
        """The head of the group of ``row``. It also puts the state and the note of that head
        on the title of the row."""
        if self.owner:
            return ""
        if self.groups_by_status:
            return self._get_status_group(row)
        if self.group_field:
            return self._get_field_group(row, row_cells)
        if self.groups_by_question:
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
        record = self.record
        labels = {"key": record.get_label(), "status": "Status"}
        if record.status_field:
            labels["status"] = record.status_field.get_label()
        labels |= {name: field.get_label() for name, field in record.fields_by_name.items()}
        for entry in record.columns:
            name = self._get_column_name(entry.field)
            listed_field, field = record.find_listed_field(entry.field, self.model.records)
            if listed_field:
                listed = self.model.records[listed_field.type]
                labels[name] = f"{listed.get_label()} {field.get_label()}"
            if entry.label:
                labels[name] = entry.label
        return labels

    def _add_layout(self, names: Sequence[str]) -> None:
        value_count = len(names) - 1 - ("status" in names)
        if value_count >= 6 or self.is_only_place_for_fields:
            layout = "sheet"
        elif value_count >= 4:
            layout = "wide"
        elif value_count >= 2 or self.groups_by_question:
            layout = "ledger"
        else:
            layout = "items"
        self.page_fields["list_layout"] = layout
        list_sort = {}
        for name in self.view.table.sort[:1]:
            column = name.lstrip("-")
            if column in names:
                direction = "descending" if name.startswith("-") else "ascending"
                list_sort[str(names.index(column))] = direction
        self.page_fields["list_sort"] = list_sort


class CalendarView(ListView, key="calendar"):
    label = "Calendar"

    async def get_block(self) -> ui.Calendar:
        page = self.page
        clock = page.clock
        month = self.month or clock.today
        first = month.replace(day=1)
        last = month.replace(day=monthrange(month.year, month.month)[1])
        monday_before = first - timedelta(days=first.weekday())
        monday_after = last + timedelta(days=7 - last.weekday())
        start, end = (
            datetime(day.year, day.month, day.day, tzinfo=clock.zone)
            for day in (monday_before, monday_after)
        )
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

    def _get_item(
        self, entry: sqlalchemy.Row, statuses: dict[int, SubjectStatus]
    ) -> schemas.RowItem:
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
            sqlalchemy.select(sqlalchemy.func.count()).select_from(
                undated.order_by(None).subquery()
            )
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
        dates = events.order_by(None).subquery()
        local = sqlalchemy.func.timezone(self.page.clock.zone.key, dates.c.moment)
        months = await self.page.session.scalars(
            sqlalchemy.select(sqlalchemy.func.date_trunc("month", local))
            .distinct()
            .where(dates.c.moment.is_not(None))
        )

        def get_distance(day: date) -> tuple[int, bool]:
            months_apart = abs((day.year - first.year) * 12 + day.month - first.month)
            is_earlier = day < first
            return months_apart, is_earlier

        return min((month.date() for month in months), key=get_distance, default=None)


class ChartView(ListView, key="chart"):
    label = "Chart"

    rows: sqlalchemy.Subquery
    # One row for each category.
    groups: sqlalchemy.Subquery
    numbers: list[ColumnElement]
    # Whether each category is a code, a few letters before a number.
    has_codes: bool

    @cached_property
    def category(self) -> spec.Field:
        return self.record.fields_by_name[self.view.chart.categories]

    @property
    def is_ordered(self) -> bool:
        return self.category.get_type(self.model.records).is_ordered or self.has_codes

    @property
    def is_over_time(self) -> bool:
        return self.category.holds_one("time")

    async def get_block(self) -> ui.Chart:
        page = self.page
        chart = self.view.chart
        self.rows = await self.select_chart_rows()
        self.numbers = [self.rows.c[f"n{index}"] for index in range(len(chart.series))]
        self.groups = (
            sqlalchemy.select(
                self.rows.c.key,
                sqlalchemy.func.count().label("rows"),
                # A category stands where its first row stands in the list.
                sqlalchemy.func.min(self.rows.c.place).label("place"),
                sqlalchemy.func.min(self.rows.c.id).label("sample_id"),
                # A sum of no number is no number: it is different from zero.
                *(sqlalchemy.func.sum(number).label(number.name) for number in self.numbers),
            )
            .group_by(self.rows.c.key)
            .subquery()
        )
        total, included = await self._count_categories()
        statement = self._select_points().limit(models.BOARD_LIMIT)
        points = (await page.session.execute(statement)).mappings().all()
        # The query gives an ordered axis last first, so that the limit keeps its end.
        if self.is_ordered:
            points = points[::-1]
        await self._add_left_out()
        keys = [point["key"] for point in points]
        links = []
        common = ""
        if self.is_over_time and keys:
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

    async def select_chart_rows(self) -> sqlalchemy.Subquery:
        """One row for each visible row, with its ``id``, its ``place`` in the list, its stored
        category as ``key``, and its number for each series as ``n0``, ``n1`` and so on."""
        fields = self.record.fields_by_name
        account = self.page.account
        category = self.category
        rows = self.model.select_visible_rows(account, self.owner)
        order, joins = await self.get_list_order(rows, self.get_table(), capped=False, related=None)
        key = self.model.get_field_value(category, rows, account)
        if category.get_type(self.model.records).column_type is str:
            key = sqlalchemy.func.nullif(key, "")
        numbers = [
            self.model.get_field_value(fields[name], rows, account).label(f"n{index}")
            for index, name in enumerate(self.view.chart.series)
        ]
        statement = sqlalchemy.select(
            rows.c.id,
            sqlalchemy.func.row_number().over(order_by=order).label("place"),
            key.label("key"),
            *numbers,
        )
        for target, condition in joins:
            statement = statement.outerjoin(target, condition)
        return statement.subquery()

    def get_table(self) -> spec.Table:
        return next((view.table for view in self.record.views if view.table), spec.Table())

    def _get_axis_words(self) -> str:
        if self.is_over_time:
            return "over time"
        return f"by {self.category.get_label()}"

    async def _count_categories(self) -> tuple[int, int]:
        """How many categories the chart has, and how many rows they add up."""
        groups = self.groups
        named = groups.c.key.is_not(None)
        counts = [
            sqlalchemy.func.count().filter(named),
            sqlalchemy.func.coalesce(sqlalchemy.func.sum(groups.c.rows).filter(named), 0),
            sqlalchemy.func.count(),
            sqlalchemy.func.coalesce(sqlalchemy.func.sum(groups.c.rows), 0),
        ]
        category_type = self.category.get_type(self.model.records)
        # Codes make an ordered axis only when each one has the same letters before its number.
        if category_type.can_be_code and not self.category.choices:
            start = sqlalchemy.func.regexp_replace(groups.c.key, "[0-9]+$", "")
            is_code = groups.c.key.regexp_match("[0-9]$") & (
                sqlalchemy.func.char_length(start) <= 5
            )
            counts.extend(
                [sqlalchemy.func.bool_and(is_code), sqlalchemy.func.count(start.distinct())]
            )
        statement = sqlalchemy.select(*counts)
        row = (await self.page.session.execute(statement)).one()
        named_total, named_rows, total, rows, *code = row
        self.has_codes = code == [True, 1]
        # An ordered axis has no place for the rows with no category.
        return (named_total, named_rows) if self.is_ordered else (total, rows)

    def _select_points(self):
        """The categories in the order in which a limit keeps them. An ordered axis comes last
        category first."""
        groups = self.groups
        category = self.category
        chart = self.view.chart
        named = groups.c.key.is_not(None)
        if self.has_codes:
            # By the number, because by the text "W12" stands before "W9".
            number = sqlalchemy.cast(
                sqlalchemy.func.substring(groups.c.key, "[0-9]+$"), sqlalchemy.Numeric
            )
            return (
                sqlalchemy.select(groups)
                .where(named)
                .order_by(number.desc(), groups.c.place.desc())
            )
        if self.is_ordered:
            return sqlalchemy.select(groups).where(named).order_by(groups.c.key.desc())
        sort = self.get_table().sort
        is_sorted_by_category = bool(sort) and sort[0].removeprefix("-") == category.name
        is_ranked = chart.kind == "bar" and not category.choices and not is_sorted_by_category
        order = [groups.c.place]
        if chart.kind == "pie" or is_ranked:
            order = [groups.c.n0.desc().nulls_last(), groups.c.place]
        elif category.choices:
            order = [_get_choice_position(category, groups.c.key), groups.c.place]
        return sqlalchemy.select(groups).order_by(named.desc(), *order)

    async def _add_left_out(self) -> None:
        session = self.page.session
        fields = self.record.fields_by_name
        labels = [fields[name].get_label() for name in self.view.chart.series]
        left_out = []
        if self.is_ordered:
            left_out.append((self.category.get_label(), self.rows.c.key.is_(None)))
        no_number = sqlalchemy.and_(*(number.is_(None) for number in self.numbers))
        if len(labels) == 1:
            left_out.append((labels[0], no_number))
        else:
            left_out.append(("", no_number))
            # A row with no number at all is not named again for each series.
            for label, number in zip(labels, self.numbers, strict=True):
                left_out.append((label, number.is_(None) & ~no_number))
        counts = [sqlalchemy.func.count().filter(condition) for _, condition in left_out]
        totals = (await session.execute(sqlalchemy.select(*counts))).one()
        for (label, condition), total in zip(left_out, totals, strict=True):
            if not total:
                continue
            statement = (
                sqlalchemy.select(self.model)
                .join(self.rows, self.rows.c.id == self.model.id)
                .where(condition)
                .order_by(self.rows.c.place)
                .limit(constants.MISSING_VALUES_ROWS)
            )
            self.add_missing(list(await session.scalars(statement)), total, label)

    def _get_times(self, keys: Sequence[datetime]) -> tuple[list[str], str]:
        """The word of each of ``keys`` on the axis, and a line that names the hour that they
        all have, or an empty text."""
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
        is_within_a_day = len(days) == 1 and len(times) > 1
        words = []
        for time in times:
            day = time.strftime(day_format)
            hour = f"{time:%H:%M}"
            tells_hour = not has_same_hour and hour != "00:00"
            if is_within_a_day:
                words.append(hour)
            elif days[time.date()] > 1 or tells_hour:
                words.append(f"{day}, {hour}")
            else:
                words.append(day)
        return words, common

    async def _get_categories(self, points: Sequence) -> tuple[list[str], list[ui.Link | None]]:
        page = self.page
        statement = sqlalchemy.select(self.model).where(
            self.model.id.in_([point["sample_id"] for point in points])
        )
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
        notes = []
        has_range = self.is_over_time or self.has_codes
        if has_range and len(categories) > 1:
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
        if self.is_over_time:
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


class TimelineView(ListView, key="timeline"):
    label = "Timeline"

    async def get_block(self) -> ui.Timeline:
        page = self.page
        session = page.session
        visible = self.model.select_visible_rows(page.account, self.owner)
        time = self.view.timeline.time
        moment = visible.c[time]
        counts = sqlalchemy.select(
            sqlalchemy.func.count(moment), sqlalchemy.func.count().filter(moment.is_(None))
        )
        dated, left_out = (await session.execute(counts.select_from(visible))).one()
        statement = sqlalchemy.select(aliased(self.model, visible))
        undated = statement.where(moment.is_(None)).order_by(visible.c.id)
        self.add_missing(
            list(await session.scalars(undated.limit(constants.MISSING_VALUES_ROWS))),
            left_out,
            self.record.fields_by_name[time].get_label(),
            is_undated=True,
        )
        dated_rows = statement.where(moment.is_not(None))
        newest_first = dated_rows.order_by(moment.desc(), visible.c.id.desc())
        if not self.owner:
            # A tab shows each row that its owner lists, as its table does.
            newest_first = newest_first.limit(models.BOARD_LIMIT)
        rows = list(await session.scalars(newest_first))[::-1]
        # With no row, load no column: a column of accounts asks its service.
        if not rows:
            return ui.Timeline()
        if dated > len(rows):
            self.page_fields["dated_total"] = dated
        return ui.Timeline(await self._list_items(rows))

    async def _list_items(self, rows: Sequence[RecordRow]) -> list[schemas.RowItem]:
        page = self.page
        record = self.record
        time = self.view.timeline.time
        # The entry already shows these as its title, its state, its time and its description.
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
        status_field = record.status_field
        items = []
        for row in rows:
            work = statuses.get(row.id)
            status = get_view_status(row, work)
            choice = row.read_value(status_field.name) if status_field else ""
            if not status and choice:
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
