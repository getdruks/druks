import re
from collections.abc import Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pydantic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
from .datastructures import EmptyNeed
from .models import RecordRow

WHOLE_VALUE = re.compile(r"{{\s*record\.(\w+)\s*}}")


class Clock:
    def __init__(self, zone: ZoneInfo) -> None:
        self.zone = zone
        self.now = datetime.now(zone)
        self.today = self.now.date()

    def get_day(self, when: datetime) -> date:
        return when.astimezone(self.zone).date()

    def get_day_line(self, day: date) -> str:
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
    """None unless the whole ``text`` is one ``http`` or ``https`` address."""
    if ui_constants.ABSOLUTE_URL.match(text) and text.split() == [text]:
        try:
            return pydantic.AnyHttpUrl(text)
        except pydantic.ValidationError:
            # The text can have no host, such as "http://[".
            return


def escape_markdown(text: str) -> str:
    marks = r"\`*_<>#|~[]"
    return text.translate(str.maketrans({mark: f"\\{mark}" for mark in marks}))


def get_cell_text(cell: ui.Value, zone: ZoneInfo) -> str:
    return cell.to_text(
        format_number=format_number, format_time=lambda when: format_time(when, zone)
    )


async def get_description(
    template: str | None, record: spec.Record, values: dict, clock: Clock
) -> str:
    """A substitution of a whole value shows it as its cell does. Expressions and filters read
    the stored value."""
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
    """The line under the title of ``row``."""
    record = row.record
    line = await get_description(record.title_description, record, values, clock)
    title, key = record.title_field, record.key_field
    is_untitled = title and not row.read_value(title.name)
    if is_untitled and key and not line:
        return f"{key.get_label()} {row.key_text()}"
    return line


def get_title_link(row: RecordRow) -> ui.Link | None:
    if row.has_page():
        return ui.Link(subject=row)
    if get_web_address(str(row)):
        return ui.Link(url=str(row))


async def get_edit_link(session: AsyncSession, need: EmptyNeed) -> ui.Link | None:
    if not need.model or not need.model.has_page() or not need.field.editable:
        return
    row = await session.get(need.model, need.row_id)
    if row.is_visible_to(await Account.get_current(session)):
        return ui.Link(
            need.model.record.action_label("Edit"),
            page=row.subject_type,
            arguments={"row_id": str(row.id), "edit": "1"},
            tone="primary",
        )


def get_row_status(row: RecordRow) -> ui.SubjectStatus:
    if field := row.record.status_field:
        return ui.SubjectStatus(row, default=spec.choice_label(row.read_value(field.name) or ""))
    return ui.SubjectStatus(row)


def get_status_text(row: RecordRow, status: SubjectStatus | None) -> str:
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
        # None, not empty, when nobody gave the names: an account then shows as its id.
        self.account_names = accounts.get(field.type)

    async def load_account_names(self) -> None:
        self.account_names = await self.field_type.load_account_names()

    def get_text_cell(self, text: str) -> ui.TextValue:
        link = ui.Link(url=text) if get_web_address(text) else None
        return ui.TextValue(text, link=link)

    def get_value_cell(self, value, day: date | None = None) -> ui.Value:
        """A time on ``day`` shows only its clock time."""
        # False and 0 are values.
        # ast-grep-ignore: rule-2
        if value is None or value == "":
            return ui.TextValue(self.field_type.empty_text)
        if self.field.many:
            return self.field_type.get_list_cell([self.get_text(each, day) for each in value])
        return self.get_item_cell(value, day)

    def get_item_cell(self, value, day: date | None = None) -> ui.Value:
        # False and 0 are values.
        # ast-grep-ignore: rule-2
        if value is None or value == "":
            return ui.TextValue("")
        if self.field.uses_choice_label:
            return ui.TextValue(spec.choice_label(value))
        return self.field_type.get_value_cell(value, self, day)

    def get_text(self, value, day: date | None = None) -> str:
        return get_cell_text(self.get_item_cell(value, day), self.clock.zone)


class StatusColumn:
    async def load(
        self, session: AsyncSession, rows: Sequence[RecordRow], account: Account | None
    ) -> None:
        """The shell reads the state of a row itself, so there is nothing to load."""

    def get_cell(self, row: RecordRow, values: dict, day: date | None = None) -> ui.Value:
        return ui.StatusValue(get_row_status(row).default, tone="neutral")


class FieldColumn(ValueCells):
    """Call ``load`` once for all the rows before ``get_cell``. ``found`` holds what the
    ``load_cells`` of the type of the field read."""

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

    def get_title_cell(self, row: RecordRow, image: File | None = None) -> ui.TextValue:
        return ui.TextValue(row.get_title(self.clock.zone), link=get_title_link(row), image=image)

    def get_linked_row(self, row: RecordRow) -> RecordRow | None:
        """None for no link, and for a linked row that the account does not see."""
        return self.found.get(row.read_value(self.field.name))

    def get_linked_page(self, row: RecordRow) -> ui.Link | None:
        linked = self.get_linked_row(row)
        return get_title_link(linked) if linked else None

    def get_cell(self, row: RecordRow, values: dict, day: date | None = None) -> ui.Value:
        """``values`` holds the number of each counted field."""
        field = self.field
        if field.key:
            return ui.TextValue(row.key_text(), link=get_title_link(row))
        if field.title:
            return self.get_title_cell(row)
        if field.is_counted:
            return self.get_value_cell(values[field.name], day)
        return self.field_type.get_row_cell(row, self, day)

    def get_line(self, row: RecordRow, values: dict) -> str:
        return get_cell_text(self.get_cell(row, values), self.clock.zone)

    def get_group_day(self, row: RecordRow) -> date | None:
        return self.field_type.get_group_day(row, self)

    def get_group(self, row: RecordRow) -> str | ui.TextValue:
        return self.field_type.get_group(row, self)

    def get_category(self, value) -> str:
        """The words of ``value`` under a point of a chart. It is empty for no value, and for a
        linked row that the account does not see."""
        # Zero is a category.
        # ast-grep-ignore: rule-2
        if value is None:
            return ""
        return self.field_type.get_held_text(value, self)

    def get_form_value(self, row: RecordRow) -> tuple[pydantic.JsonValue, ui.Link | None]:
        return self.field_type.get_form_value(row, self)


class PathColumn(ValueCells):
    """The cells of a path through a list, such as ``copies.goes_out``."""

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
        visible = listed.select_visible_rows(account)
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
        cells = [self.get_value_cell(each, day) for each in self.found.get(row.id, [])]
        return [get_cell_text(cell, self.clock.zone) for cell in cells]
