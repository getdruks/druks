"""The cells of a page of an App file: what a page shows for a value of a row."""

import re
from collections.abc import Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pydantic
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from druks import ui
from druks.accounts.models import Account
from druks.core.utils.numbers import format_number
from druks.core.utils.time import format_day, format_time
from druks.durable.schemas import SubjectStatus
from druks.files import File
from druks.prompts.resolver import render_text
from druks.ui import constants as ui_constants
from druks.ui.blocks import get_status_word

from . import spec
from .models import RecordRow

# A template part that holds only the value of one field of the row.
WHOLE_VALUE = re.compile(r"{{\s*record\.(\w+)\s*}}")


class Clock:
    """The moment at which a page is made, in the timezone of its reader."""

    def __init__(self, zone: ZoneInfo) -> None:
        self.zone = zone
        self.now = datetime.now(zone)
        self.today = self.now.date()

    def get_day(self, when: datetime) -> date:
        return when.astimezone(self.zone).date()

    def get_day_line(self, day: date) -> str:
        """The line of ``day`` above a group of rows on a list or on Overview."""
        prefixes = {-1: "Yesterday · ", 0: "Today · ", 1: "Tomorrow · "}
        return prefixes.get((day - self.today).days, "") + format_day(day, self.today)


def is_picture(file: ui.FileSummary | File | None) -> bool:
    return bool(file) and file.content_type in {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/avif",
    }


def get_web_address(text: str) -> pydantic.AnyHttpUrl | None:
    """``text`` as an address, when it is one ``http`` or ``https`` address."""
    if ui_constants.ABSOLUTE_URL.match(text) and text.split() == [text]:
        try:
            return pydantic.AnyHttpUrl(text)
        except pydantic.ValidationError:
            # The text can have no host, such as "http://[".
            return


def escape_markdown(text: str) -> str:
    """Keep plain words literal in a Markdown panel."""
    marks = r"\`*_<>#|~[]"
    return text.translate(str.maketrans({mark: f"\\{mark}" for mark in marks}))


def get_cell_text(cell: ui.Value, zone: ZoneInfo) -> str:
    """The words of ``cell``, for a place that shows a text: a value of a path through a
    list, and a value with a small line under it. A text with a link is its words
    alone."""
    return cell.to_text(
        format_number=format_number, format_time=lambda when: format_time(when, zone)
    )


async def get_description(
    template: str | None, record: spec.Record, values: dict, clock: Clock
) -> str:
    """The words of ``template`` for a row of ``record``. A substitution of a whole value shows
    it as its cell does. Expressions and filters still read the stored value."""
    shown = {}

    def substitute(match: re.Match) -> str:
        name = match[1]
        if name not in values:
            return match[0]
        cells = ValueCells(record.fields_by_name[name], clock)
        shown[name] = get_cell_text(cells.get_value_cell(values[name]), clock.zone)
        return "{{ shown." + name + " }}"

    template = WHOLE_VALUE.sub(substitute, template or "")
    return await render_text(template, record=values, shown=shown)


async def get_title_line(row: RecordRow, values: dict, clock: Clock) -> str:
    """The line under the title of ``row``. A row with an empty title gets its key."""
    record = row.record
    line = await get_description(record.title_description, record, values, clock)
    title, key = record.title_field, record.key_field
    if not line and title and key and not row.read_value(title.name):
        return f"{key.get_label()} {row.key_text()}"
    return line


def get_title_link(row: RecordRow) -> ui.Link | None:
    """What the title of ``row`` opens: the page of the row when it has one. A row with no
    page can have the address of a site as its name, and its title then opens that site."""
    if row.has_page():
        return ui.Link(subject=row)
    if get_web_address(str(row)):
        return ui.Link(url=str(row))


def get_row_status(row: RecordRow) -> ui.SubjectStatus:
    """The state of ``row``. While no workflow gives it one, it shows the value of the
    ``status`` field of the record."""
    if field := row.record.status_field:
        return ui.SubjectStatus(row, default=spec.choice_label(row.read_value(field.name) or ""))
    return ui.SubjectStatus(row)


def get_status_text(row: RecordRow, status: SubjectStatus | None) -> str:
    """The word that ``row`` shows for ``status``, where the work on it stands."""
    if not status:
        return ""
    return get_status_word(
        status.gate,
        status.state,
        default=get_row_status(row).default,
        is_approval=status.is_approval,
        waiting_for=status.waiting_for,
        approved=status.approved,
    )


class ValueCells:
    """The cells of the values of ``field``, for the reader of ``clock``. ``records`` are the
    records that the field can name. ``account_names`` holds the names of the accounts that a
    value can hold, by their ids: what ``load_account_names`` read, or what ``accounts``
    holds for the service of the field."""

    def __init__(
        self,
        field: spec.Entry,
        clock: Clock,
        records: dict[str, spec.Record] | None = None,
        accounts: dict[str, dict[str, str]] | None = None,
    ) -> None:
        accounts = accounts or {}
        self.field = field
        self.clock = clock
        self.field_type = field.get_type(records, accounts)
        self.account_names = accounts.get(field.type, {})

    async def load_account_names(self) -> None:
        self.account_names = await self.field_type.load_account_names()

    def get_text_cell(self, text: str) -> ui.TextValue:
        """The cell of ``text``. A text that is one web address opens that address."""
        link = ui.Link(url=text) if get_web_address(text) else None
        return ui.TextValue(text, link=link)

    def get_value_cell(self, value, day: date | None = None) -> ui.Value:
        """The cell of ``value``, which the field itself holds: a single value, or the words of
        each value of a list in the same order. A time on ``day`` shows only its hour."""
        # False and 0 are values.
        # ast-grep-ignore: rule-2
        if value is None or value == "":
            return ui.TextValue(self.field_type.empty_text)
        if self.field.many:
            return self.field_type.get_list_cell([self.get_text(each, day) for each in value])
        return self.get_item_cell(value, day)

    def get_item_cell(self, value, day: date | None = None) -> ui.Value:
        """The cell of one value, also of one in a list."""
        # False and 0 are values.
        # ast-grep-ignore: rule-2
        if value is None or value == "":
            return ui.TextValue("")
        if self.field.uses_choice_label:
            return ui.TextValue(spec.choice_label(value))
        return self.field_type.get_value_cell(value, self, day)

    def get_text(self, value, day: date | None = None) -> str:
        """The words of one value."""
        return get_cell_text(self.get_item_cell(value, day), self.clock.zone)


class StatusColumn:
    """The column ``status``: where the work on each row stands."""

    async def load(
        self, session: AsyncSession, rows: Sequence[RecordRow], account: Account | None
    ) -> None:
        """The shell reads the state of a row itself, so there is nothing to load."""

    def get_cell(self, row: RecordRow, values: dict, day: date | None = None) -> ui.Value:
        return ui.StatusValue(get_row_status(row).default, tone="neutral")


class FieldColumn(ValueCells):
    """The cells of one field of the rows of ``model``. ``load`` reads what they show from
    other tables, once for all the rows, and ``get_cell`` then writes the cell of each row.

    ``found`` holds what ``load`` read, as the type of the field says: the linked rows that
    the account sees by their ids, the usernames by the ids of the accounts, the names of the
    agents by their slugs, or the ids of the files that someone deleted. A field that lists
    rows holds no column, so ``found`` is its cell for each row, by the id of the row: the
    number of the listed rows that the account sees, or with ``has_chips`` a chip for each of
    them. It is empty for a field that holds its own value."""

    def __init__(
        self, model: type[RecordRow], field: spec.Field, clock: Clock, *, has_chips: bool = False
    ) -> None:
        super().__init__(field, clock, model.records)
        self.model = model
        self.has_chips = has_chips
        self.found = {}

    async def load(
        self, session: AsyncSession, rows: Sequence[RecordRow], account: Account | None
    ) -> None:
        await self.load_account_names()
        self.found = await self.field_type.load_cells(self, session, rows, account)

    async def load_linked_rows(
        self, session: AsyncSession, rows: Sequence[RecordRow], account: Account | None
    ) -> dict[int, RecordRow]:
        """The rows that the field of ``rows`` links and that the account sees, by their ids."""
        linked = self.model.get_model(self.field.type)
        visible = linked.get_visible_rows(account)
        linked_ids = [row_id for row in rows if (row_id := row.read_value(self.field.name))]
        linked_rows = await session.scalars(
            select(aliased(linked, visible)).where(visible.c.id.in_(linked_ids))
        )
        return {row.id: row for row in linked_rows}

    async def load_listed_rows(
        self, session: AsyncSession, rows: Sequence[RecordRow], account: Account | None
    ) -> dict[int, ui.NumberValue | list[ui.TextValue]]:
        """The cell of each of ``rows``, by its id: the number of the rows that it lists, or a
        chip for each of them."""
        ids = [row.id for row in rows]
        listed = self.model.get_model(self.field.type)
        visible = listed.get_visible_rows(account)
        owner_id = visible.c[self.model.record.link_column]
        if not self.has_chips:
            statement = select(owner_id, func.count()).where(owner_id.in_(ids)).group_by(owner_id)
            counts = dict((await session.execute(statement)).all())
            return {row_id: ui.NumberValue(counts.get(row_id, 0)) for row_id in ids}
        statement = (
            select(owner_id, aliased(listed, visible))
            .where(owner_id.in_(ids))
            .order_by(owner_id, visible.c.id)
        )
        entries = (await session.execute(statement)).all()
        pictures = await listed.get_pictures(session, [each for _, each in entries])
        chips = {row_id: [] for row_id in ids}
        for row_id, each in entries:
            chips[row_id].append(
                ui.TextValue(
                    each.get_title(self.clock.zone),
                    link=get_title_link(each),
                    image=pictures.get(each.id),
                )
            )
        return chips

    def get_linked_row(self, row: RecordRow) -> RecordRow | None:
        """The row that the field of ``row`` links, when the account sees it."""
        return self.found.get(row.read_value(self.field.name))

    def get_linked_page(self, row: RecordRow) -> ui.Link | None:
        """What the title of the row that the field of ``row`` links opens."""
        linked = self.get_linked_row(row)
        return get_title_link(linked) if linked else None

    def get_cell(self, row: RecordRow, values: dict, day: date | None = None) -> ui.Value:
        """The cell of ``row``. ``values`` holds the number of each counted field. A title or
        key opens the page of its row when it has one. This also applies to the title or key
        of a linked row. ``get_value_cell`` writes each other value, from ``day``."""
        field = self.field
        if field.key:
            return ui.TextValue(row.key_text(), link=get_title_link(row))
        if field.title:
            return ui.TextValue(row.get_title(self.clock.zone), link=get_title_link(row))
        if field.is_counted:
            return self.get_value_cell(values[field.name], day)
        return self.field_type.get_row_cell(row, self, day)

    def get_line(self, row: RecordRow, values: dict) -> str:
        """The words of the cell of ``row``, for an entry of a timeline."""
        return get_cell_text(self.get_cell(row, values), self.clock.zone)

    def get_group_day(self, row: RecordRow) -> date | None:
        """The day that heads the group of ``row``, when the field holds a time."""
        return self.field_type.get_group_day(row, self)

    def get_group(self, row: RecordRow) -> str | ui.TextValue:
        """What heads the group of ``row``: the row that the field links, the day of its time,
        or its choice. It is empty for a field with no value, and for a linked row that the
        account does not see."""
        return self.field_type.get_group(row, self)

    def get_category(self, value) -> str:
        """The words of ``value``, which a row holds, under a point of a chart. It is empty for
        no value, and for a linked row that the account does not see."""
        # Zero is a category.
        # ast-grep-ignore: rule-2
        if value is None:
            return ""
        return self.field_type.get_held_text(value, self)

    def get_form_value(self, row: RecordRow) -> tuple[pydantic.JsonValue, ui.Link | None]:
        """What the field of an edit starts with for ``row``, and the page of the linked row
        that it starts on. A link starts with the key of the linked row, a user with the
        username and a sign-in with the name of the row. An upload holds the file of the row,
        unless someone deleted the file."""
        return self.field_type.get_form_value(row, self)


class PathColumn(ValueCells):
    """The cells of a path through a list of the rows of ``model`` to ``field`` of the
    listed rows, such as ``copies.goes_out``. Each cell shows the different values that the
    account sees, in their order, as words."""

    def __init__(
        self, model: type[RecordRow], listed_field: spec.Field, field: spec.Field, clock: Clock
    ) -> None:
        super().__init__(field, clock, model.records)
        self.model = model
        self.listed_field = listed_field
        self.found = {}

    async def load(
        self, session: AsyncSession, rows: Sequence[RecordRow], account: Account | None
    ) -> None:
        listed = self.model.get_model(self.listed_field.type)
        visible = listed.get_visible_rows(account)
        owner_id = visible.c[self.model.record.link_column]
        value = listed.get_field_value(self.field, visible, account)
        statement = (
            select(owner_id, value)
            .where(owner_id.in_([row.id for row in rows]), value.is_not(None))
            .distinct()
            .order_by(owner_id, value)
        )
        self.found = {}
        for row_id, each in await session.execute(statement):
            self.found.setdefault(row_id, []).append(each)
        await self.load_account_names()

    def get_cell(self, row: RecordRow, values: dict, day: date | None = None) -> ui.TextValue:
        if self.field_type.holds_account and not self.account_names:
            return ui.TextValue("Not connected")
        texts = self.list_texts(row, day)
        if len(texts) > 1:
            return ui.TextValue(f"{', '.join(texts[:-1])} and {texts[-1]}")
        return ui.TextValue("".join(texts))

    def get_line(self, row: RecordRow, values: dict) -> str:
        return ", ".join(self.list_texts(row))

    def list_texts(self, row: RecordRow, day: date | None = None) -> list[str]:
        """The words of each different value of the rows that ``row`` lists."""
        cells = [self.get_value_cell(each, day) for each in self.found.get(row.id, [])]
        return [get_cell_text(cell, self.clock.zone) for cell in cells]
